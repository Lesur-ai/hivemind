import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, PORTAL_BOOTSTRAP, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';

// #1520 preserves this complete legacy-renderer oracle on the legacy entry.
// React composition equivalents: SV-BASE/ACTIVITY/SHORT/MID/LONG/SETTINGS and SWITCH.
test.skip(REACT_ENTRY, 'Legacy Space renderer; selected React route uses the accepted Space V2 module suites');

import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { notifications, openSpaceDetails, toggleSpaceDetails } from './fixtures/space-hooks.mjs';

// #603: Review rule changes before saving, on the real admin bundle with a
// controlled API (§17.9). Every request is intercepted.
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const STATIC = process.env.HM_RULES_STATIC_ROOT || path.join(ROOT, 'src/live_mem/static');
const ORIGIN = process.env.HM_RULES_ORIGIN || 'http://127.0.0.1:18603';
const PROOF = process.env.HIVEMIND_QA603_CAPTURE_DIR || path.join(ROOT, 'proof-artifacts/portal-603');
async function compareRulesDS(page, label, interaction) {
    return compareDashboardDesignSystem(page, label, interaction, {
        selector: '.hm-rules-panel .hm-coss,.hm-rules-dialog .hm-coss', screen: 'space',
        minimumNodes: label.endsWith('-read') ? 5 : 20,
        outputDir: path.join(PROOF, 'catalogue'),
    });
}
const VIEWPORTS = [[1440, 900], [768, 1024], [390, 844]];
const HOSTILE = '<img src=x onerror="window.__xss=1">';
const BASE = [
    '# Memory Bank Rules',
    '',
    '## Consolidation',
    '- Keep decisions with their date.',
    '- Merge progress notes weekly.',
    '- activeContext.md max 4 KB.',
    '- Never drop open questions.',
    '',
    '## Files',
    '- productContext.md',
    '- systemPatterns.md',
    '- techContext.md',
    '- progress.md',
    '',
].join('\n');
const DRAFT = BASE
    .replace('- Merge progress notes weekly.', '- Merge progress notes per milestone.')
    .replace('- activeContext.md max 4 KB.', '- activeContext.md max 6 KB.')
    .replace('- Never drop open questions.', `- Never drop open questions.\n- Tag each item with its source agent. ${HOSTILE}`)
    .replace('- progress.md', '- progress.md\n- decisions.md');

async function setup(page, { permissions = ['read', 'write', 'manage'], tools = {}, ready = true } = {}) {
    const state = { calls: [], rules: BASE, unexpected: [], errors: [] };
    state.reads = tool => state.calls.filter(call => call.tool === tool);
    page.on('pageerror', error => state.errors.push(error.message));
    await page.addInitScript(() => { window.__xss = 0; window.__rulesCSP = []; document.addEventListener('securitypolicyviolation', event => window.__rulesCSP.push({ directive: event.effectiveDirective, source: event.sourceFile, blocked: event.blockedURI, disposition: event.disposition })); });
    await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        const json = data => route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
        if (url.origin !== ORIGIN) { state.unexpected.push(url.href); return route.abort(); }
        if (route.request().method() === 'GET' && ['/api/auth17/browser/providers', '/api/auth17/browser/session'].includes(url.pathname)) {
            return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: 'auth_runtime_state' }) });
        }
        if (url.pathname === '/api/spaces') return json({ status: 'ok', spaces: [{ space_id: 'demo' }] });
        if (url.pathname === '/health') return json({ version: 'qa-603' });
        if (url.pathname === '/api/admin/mesh/availability') return route.fulfill({ status: 404, body: '' });
        if (url.pathname === '/api/tool') {
            const call = route.request().postDataJSON(); state.calls.push(call);
            const args = call.arguments || {};
            if (tools[call.tool]) return json(await tools[call.tool](args, state));
            if (call.tool === 'system_whoami') return json({ status: 'ok', client_name: 'qa-603', permissions, token_hash: 'sha256:' + '3'.repeat(64) });
            if (call.tool === 'space_info') return json({ status: 'ok', space_id: 'demo', description: 'Rules review QA', owner: 'qa', created_at: '2026-09-01T00:00:00Z', hive_status_label: 'local_only', live: { notes_count: 3, total_size: 900 }, bank: { files_count: 6, total_size: 51000, files: [] }, consolidation_count: 4 });
            if (call.tool === 'space_rules') return json({ status: 'ok', space_id: 'demo', rules: state.rules });
            if (call.tool === 'backup_create') return json({ status: 'created', backup_id: 'demo/2026-10-11T10-00-00', space_id: 'demo', files_count: 9, total_size: 52000 });
            if (call.tool === 'space_update_rules') {
                state.rules = args.rules;
                return json({ status: 'ok', space_id: 'demo', rules_size: new TextEncoder().encode(args.rules).length, message: 'Rules updated' });
            }
            state.unexpected.push(call);
            return json({ status: 'error', message: `Unexpected fixture tool: ${call.tool}` });
        }
        // Live mode serves the production-built document/assets through the actual
        // Python middleware or WAF; only API answers are controlled synthetic data.
        if (process.env.HM_RULES_ORIGIN) return route.continue();
        const relative = url.pathname === '/' + PORTAL_ENTRY || url.pathname === '/' ? PORTAL_ENTRY : url.pathname.startsWith('/static/') ? url.pathname.slice(8) : '';
        const file = path.join(STATIC, relative);
        if (relative && file.startsWith(STATIC) && fs.existsSync(file) && fs.statSync(file).isFile()) {
            const types = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
            return route.fulfill({ contentType: types[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file) });
        }
        state.unexpected.push(url.pathname);
        return route.fulfill({ status: 404, body: '' });
    });
    const response = await page.goto(`${ORIGIN}/${process.env.HM_RULES_ORIGIN ? 'admin' : PORTAL_ENTRY}#/spaces/demo/rules`);
    if (process.env.HM_RULES_ORIGIN) expect(response.headers()['content-security-policy']).toContain("script-src 'self'");
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    if (ready) await expect(page.locator('#sdRulesPanel .markdown-body')).toContainText('Memory Bank Rules');
    if (ready && REACT_ENTRY) await expect(page.locator('#sdRulesPanel [data-slot=button]')).toHaveCount(permissions.includes('manage') ? 1 : 0);
    return state;
}

const dialog = page => page.locator('#adminModal .modal-card');
const confirm = page => page.locator('#modalConfirmBtn');
const backup = page => REACT_ENTRY ? page.getByRole('checkbox', { name: 'Create a backup of demo before saving' }) : page.locator('#sdRulesBackup');

async function openAndEdit(page, draft = DRAFT) {
    await page.getByRole('button', { name: 'Edit rules' }).click();
    await expect(dialog(page).locator('#modalTitle')).toHaveText('Review rule changes');
    await expect(confirm(page)).toHaveText('Review changes');
    if (REACT_ENTRY) await expect.soft(page.locator('#sdRulesInput'), 'R4-F3: the editor focuses the textarea before typing').toBeFocused();
    await page.locator('#sdRulesInput').fill(draft);
    const viewport = page.viewportSize(), theme = await page.locator('html').getAttribute('data-hm-theme');
    await capture(page, `${theme}-${viewport.width}x${viewport.height}-00-edit`);
    if (REACT_ENTRY && viewport.width === 1440) await compareRulesDS(page, `${viewport.width}-edit`);
    await confirm(page).click();
    await expect(page.locator('#sdRulesChanges')).toBeVisible();
}

async function capture(page, name) {
    fs.mkdirSync(PROOF, { recursive: true });
    await page.screenshot({ path: path.join(PROOF, `${name}.png`), animations: 'disabled' });
}

async function expectNoOverflow(page) {
    const overflow = await page.evaluate(() => {
        const card = document.querySelector('#adminModal .modal-card');
        return {
            page: document.documentElement.scrollWidth > innerWidth + 1,
            card: card.getBoundingClientRect().right > innerWidth + 1 || card.scrollWidth > card.clientWidth + 1,
        };
    });
    expect(overflow).toEqual({ page: false, card: false });
}

function expectClean(state) {
    expect(state.unexpected).toEqual([]);
    expect(state.errors).toEqual([]);
}

for (const theme of ['light', 'dark']) for (const [width, height] of VIEWPORTS) {
    test(`603 reviews, backs up and saves rules at ${width}x${height} (${theme})`, async ({ page }) => {
        await page.emulateMedia({ colorScheme: theme });
        await page.setViewportSize({ width, height });
        const state = await setup(page);
        await capture(page, `${theme}-${width}x${height}-01-rules-tab`);
        if (REACT_ENTRY) {
            await compareRulesDS(page, `${width}-read`);
            const details = page.locator('.hm-space-details');
            const disclosure = details.getByRole('button', { name: 'Space details', exact: true });
            await openSpaceDetails(page);
            await expect(disclosure).toHaveAttribute('aria-expanded', 'true');
            // Reuse the WCAG luminance calculation from admin_visual_qa; this
            // missing condition is the retained island open on the Rules route.
            const contrast = await details.locator('[data-slot=collapsible-trigger],.hm-space-figure,dd,[data-space-kv] .hm-space-code').evaluateAll(nodes => {
                const rgb = color => color.match(/[\d.]+/g).map(Number);
                const compose = (front, back) => front.slice(0, 3).map((value, i) => value * (front[3] ?? 1) + back[i] * (1 - (front[3] ?? 1)));
                const luminance = values => values.map(value => value / 255).map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4).reduce((sum, value, i) => sum + value * [.2126, .7152, .0722][i], 0);
                return nodes.filter(el => el.getClientRects().length).map(el => {
                    let background = [255, 255, 255];
                    const ancestors = [];
                    for (let node = el; node; node = node.parentElement) ancestors.unshift(node);
                    for (const node of ancestors) background = compose(rgb(getComputedStyle(node).backgroundColor), background);
                    const foreground = compose(rgb(getComputedStyle(el).color), background);
                    const a = luminance(foreground), b = luminance(background);
                    return { text: el.textContent.trim(), ratio: (Math.max(a,b) + .05) / (Math.min(a,b) + .05) };
                });
            });
            expect(contrast.length).toBeGreaterThan(5);
            expect.soft(contrast.filter(item => item.ratio < 4.5), 'R4-F1: open Space details stay readable after DS frame integration').toEqual([]);
            await expect(details.locator('#sdFrameDetails')).toBeInViewport();
            await capture(page, `${theme}-${width}x${height}-05-details`);
            await toggleSpaceDetails(page);
        }
        await openAndEdit(page);

        if (REACT_ENTRY) {
            await expect(page.locator('#sdRulesInput')).toHaveAttribute('data-slot', 'textarea');
            await expect(confirm(page)).toHaveAttribute('data-slot', 'button');
            // Shared pointer oracle checks the 44px target, including hit testing,
            // while catalogue controls retain their 32/40px paint geometry.
            expect(await smallTouchTargets(page, '#adminModal button, .sd-rules-backup label')).toEqual([]);
            await expect(page.locator('#sdRulesPanel [data-slot="card"]')).toHaveCount(1);
            await expect(dialog(page).locator('[data-slot="card"]')).toHaveCount(1);
            await expect(page.locator('#portalSpaceFrame')).not.toHaveAttribute('data-hm-theme', 'light');
            const paints = await page.locator('#sdRulesPanel [data-slot="card"]').evaluate(el => {
                const css = getComputedStyle(el), heading = getComputedStyle(el.querySelector('h2'));
                const sample = document.createElement('span'); sample.style.color = 'var(--hm-color-text-default)'; el.append(sample);
                const foreground = getComputedStyle(sample).color; sample.remove();
                return { family: css.fontFamily, text: css.color, foreground, heading: heading.fontFamily };
            });
            expect(paints.family).toContain('Instrument Sans');
            expect(paints.heading).toContain('Instrument Sans');
            expect(paints.text).toBe(paints.foreground);
        }
        // Changes: counts, side-by-side (or stacked) diff, escaped hostile text.
        const counts = page.locator('#sdRulesCounts');
        await expect(counts).toContainText('+4');
        await expect(counts).toContainText('−2');
        const diff = page.locator('#sdRulesChanges');
        await expect(diff.locator('.sd-diff-cell--old', { hasText: 'Merge progress notes weekly.' })).toBeVisible();
        await expect(diff.locator('.sd-diff-cell--new', { hasText: 'Merge progress notes per milestone.' })).toBeVisible();
        await expect(diff.locator('.sd-diff-cell--new', { hasText: HOSTILE })).toBeVisible();
        await expect(diff.locator('img')).toHaveCount(0);
        await expect(backup(page)).toBeChecked();
        await expect(page.locator('.sd-rules-backup')).toContainText('Create a backup of demo before saving');
        await expect(page.locator('.sd-rules-warning')).toContainText('Replaces all rules.');
        await expect(page.locator('.sd-rules-warning')).toContainText('the last save wins');
        await expect(confirm(page)).toHaveText('Back up & save rules');
        const stacked = width < 640;
        const [left, right] = await Promise.all([
            diff.locator('.sd-diff-cell--old', { hasText: 'weekly' }).boundingBox(),
            diff.locator('.sd-diff-cell--new', { hasText: 'per milestone' }).boundingBox(),
        ]);
        if (stacked) expect(right.y).toBeGreaterThan(left.y);
        else { expect(right.x).toBeGreaterThan(left.x); expect(Math.abs(right.y - left.y)).toBeLessThan(2); }
        await expectNoOverflow(page);
        await capture(page, `${theme}-${width}x${height}-02-changes`);
        if (REACT_ENTRY) {
            await compareRulesDS(page, `${width}-changes`);
            if (width === 1440) {
                await compareRulesDS(page, `${width}-hover`, { kind: 'hover', target: '#modalConfirmBtn' });
                await compareRulesDS(page, `${width}-focus`, { kind: 'focus', target: '#sdRulesModes [data-mode="edit"]' });
            }
        }

        // Preview renders sanitized Markdown.
        await page.locator('#sdRulesModes [data-mode="preview"]').click();
        await expect(page.locator('#sdRulesPreview h2', { hasText: 'Consolidation' })).toBeVisible();
        await expect(page.locator('#sdRulesPreview img')).toHaveCount(0);
        await expectNoOverflow(page);
        await capture(page, `${theme}-${width}x${height}-03-preview`);
        if (REACT_ENTRY) await compareRulesDS(page, `${width}-preview`);

        // Save: re-read, backup, re-read, write, after-action read.
        state.calls.length = 0;
        await confirm(page).click();
        await expect(page.locator('#adminModal')).toBeHidden();
        expect(state.calls.map(call => call.tool)).toEqual(['space_rules', 'backup_create', 'space_rules', 'space_update_rules', 'space_rules']);
        expect(state.reads('backup_create')[0].arguments).toEqual({ space_id: 'demo', description: 'Before rules update' });
        expect(state.reads('space_update_rules')[0].arguments).toEqual({ space_id: 'demo', rules: DRAFT });
        await expect(notifications(page)).toContainText('Backup demo/2026-10-11T10-00-00 created first.');
        await expect(page.locator('#sdRulesPanel .markdown-body')).toContainText('decisions.md');
        expect(await page.evaluate(() => window.__xss)).toBe(0);
        // Chromium 1248 reports DOMPurify's detached parsing of the hostile
        // fixture before the sanitizer removes its attributes. Those attempts
        // must be enforced/blocked; every other CSP violation remains an error.
        // Keep execution and the actual live DOM independently strict too.
        const sanitizer = new URL('/static/vendor/purify.min.js', ORIGIN).href;
        const violations = await page.evaluate(() => window.__rulesCSP);
        expect(violations.filter(event => !(event.directive === 'script-src-attr'
            && event.source === sanitizer && event.blocked === 'inline'
            && event.disposition === 'enforce'))).toEqual([]);
        await expect(page.locator('[onerror],[onclick],[onload]')).toHaveCount(0);
        await capture(page, `${theme}-${width}x${height}-04-saved`);
        expectClean(state);
    });
}

test('603 backup failure stops the save and keeps the draft', async ({ page }) => {
    const state = await setup(page, { tools: { backup_create: () => ({ status: 'error', message: 'Backup storage <unavailable>' }) } });
    await openAndEdit(page);
    await confirm(page).click();
    await expect(page.locator('#sdRulesStatus')).toContainText('Backup failed');
    await expect(page.locator('#sdRulesStatus [role=alert]')).toContainText('Backup failed');
    await expect(page.locator('#sdRulesStatus')).toContainText('The rules were not saved.');
    await expect(page.locator('#sdRulesStatus .server-msg-text')).toHaveText('Backup storage <unavailable>');
    await expect(page.locator('#adminModal')).toBeVisible();
    expect(state.reads('space_update_rules')).toEqual([]);
    expect(state.rules).toBe(BASE);
    await page.locator('#sdRulesModes [data-mode="edit"]').click();
    await expect(page.locator('#sdRulesInput')).toHaveValue(DRAFT);
    await expect(confirm(page)).toHaveText('Review changes');
    await capture(page, 'backup-failure');
    expectClean(state);
});

test('603 permission denial is shown verbatim without saving', async ({ page }) => {
    const denied = "The 'manage' permission is required for this operation";
    const state = await setup(page, { tools: { space_update_rules: () => ({ status: 'error', message: denied }) } });
    await openAndEdit(page);
    await confirm(page).click();
    await expect(page.locator('#sdRulesStatus')).toContainText('The rules were not saved');
    await expect(page.locator('#sdRulesStatus')).toContainText('Backup demo/2026-10-11T10-00-00 was created. The stored rules are unchanged.');
    expect(state.calls.map(call => call.tool).slice(-2)).toContain('space_rules');
    await expect(page.locator('#sdRulesStatus .server-msg-text')).toHaveText(denied);
    await expect(page.locator('#adminModal')).toBeVisible();
    expectClean(state);
});

for (const boundary of ['before-backup', 'after-backup']) test(`603 concurrent change requires a new review (${boundary})`, async ({ page }) => {
    const OTHER = BASE.replace('- techContext.md', '- techContext.md\n- glossary.md');
    const state = await setup(page, { tools: boundary === 'after-backup' ? { backup_create: (_args, live) => { live.rules = OTHER; return { status: 'created', backup_id: 'concurrent-backup' }; } } : {} });
    await openAndEdit(page);
    if (boundary === 'before-backup') state.rules = OTHER;
    state.calls.length = 0;
    await confirm(page).click();
    await expect(page.locator('#sdRulesStatus')).toContainText('The stored rules changed after you opened the editor');
    expect(state.calls.map(call => call.tool)).toEqual(boundary === 'before-backup' ? ['space_rules'] : ['space_rules', 'backup_create', 'space_rules']);
    await expect(page.locator('#sdRulesChanges .sd-diff-cell--old', { hasText: 'glossary.md' })).toBeVisible();
    await capture(page, 'concurrent-change');
    state.calls.length = 0;
    await confirm(page).click();
    await expect(page.locator('#adminModal')).toBeHidden();
    expect(state.calls.map(call => call.tool)).toEqual(['space_rules', 'backup_create', 'space_rules', 'space_update_rules', 'space_rules']);
    expect(state.rules).toBe(DRAFT);
    expectClean(state);
});

test('603 explicit opt-out saves without a backup', async ({ page }) => {
    const state = await setup(page);
    await openAndEdit(page);
    await backup(page).uncheck();
    await expect(confirm(page)).toHaveText('Save rules without backup');
    state.calls.length = 0;
    await confirm(page).click();
    await expect(page.locator('#adminModal')).toBeHidden();
    expect(state.calls.map(call => call.tool)).toEqual(['space_rules', 'space_update_rules', 'space_rules']);
    await expect(notifications(page)).toContainText('No backup was created.');
    expectClean(state);
});

for (const permissions of [['read', 'write'], ['read']]) test(`603 ${permissions.join('/')} sees the rules without the editor`, async ({ page }) => {
    const state = await setup(page, { permissions });
    await expect(page.getByRole('button', { name: 'Edit rules' })).toHaveCount(0);
    expect(state.reads('backup_create')).toEqual([]);
    expectClean(state);
});

// Gap beyond the runtime oracle: the React presentation must use the host's
// actual keyboard trap/return-focus and must drop a pending editor on close.
test('1200 host focus, replacement and late continuation stay bound to the editor', async ({ page }) => {
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    let reread = false;
    const state = await setup(page, { tools: { space_rules: async (_args, live) => {
        if (reread) await pending;
        return { status: 'ok', rules: live.rules };
    } } });
    await openAndEdit(page);
    const modal = page.locator('#adminModal');
    await confirm(page).focus();
    await page.keyboard.press('Tab');
    expect(await modal.evaluate(node => node.contains(document.activeElement))).toBe(true);
    reread = true;
    const rereadResponse = page.waitForResponse(response => response.url().endsWith('/api/tool')
        && response.request().postDataJSON().tool === 'space_rules');
    state.calls.length = 0;
    await confirm(page).click();
    await expect(confirm(page)).toBeDisabled();
    await expect(dialog(page)).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(modal).toBeHidden();
    await expect(page.getByRole('button', { name: 'Edit rules' })).toBeFocused();
    release();
    await (await rereadResponse).finished();
    await expect.poll(() => state.calls.map(call => call.tool)).toEqual(['space_rules']);
    reread = false;
    await page.getByRole('button', { name: 'Edit rules' }).click();
    await expect(page.locator('#sdRulesInput')).toHaveValue(BASE);
    await page.getByRole('button', { name: 'Cancel', exact: true }).click();
    expect(state.calls.map(call => call.tool)).toEqual(['space_rules']);
    expect(state.rules).toBe(BASE);
    expectClean(state);
});

// The transaction runtime cannot prove the consumer's visual state mapping.
for (const status of ['not_found', 'error', 'read_only', 'rate_limited', 'truncated']) {
    test(`1200 Rules ${status} state is safe text without an edit action`, async ({ page }) => {
        const state = await setup(page, { ready: false, tools: {
            space_rules: () => ({ status, message: 'Unavailable <img src=x onerror="window.__xss=1">' }),
        } });
        const panel = page.locator('#sdRulesPanel');
        await expect(panel).not.toBeEmpty();
        const unavailable = ['read_only', 'rate_limited', 'truncated'].includes(status);
        if (unavailable) await expect(panel).toContainText('Not available');
        else if (status === 'not_found') await expect(panel).toContainText('No rules file for this space');
        else await expect(panel).toContainText("Couldn't load");
        await expect(panel.getByRole('button', { name: 'Retry', exact: true })).toHaveCount(status === 'error' ? 1 : 0);
        await expect(panel.getByRole('button', { name: 'Edit rules' })).toHaveCount(0);
        await expect(panel.locator('img')).toHaveCount(0);
        expect(await page.evaluate(() => window.__xss)).toBe(0);
        await capture(page, `state-${status}`);
        expectClean(state);
    });
}

test('1200 loading then a long hostile draft remains editable through failure', async ({ page }) => {
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    const state = await setup(page, { ready: false, tools: {
        space_rules: async (_args, live) => { await pending; return { status: 'ok', rules: live.rules }; },
        backup_create: () => ({ status: 'error', message: 'Storage unavailable' }),
    } });
    await expect(page.locator('#sdRulesPanel')).toContainText('Loading rules');
    await capture(page, 'state-loading');
    release();
    await expect(page.locator('#sdRulesPanel .markdown-body')).toContainText('Memory Bank Rules');
    const draft = `${HOSTILE}\n${'long rules '.repeat(4500)}`;
    await openAndEdit(page, draft);
    await expectNoOverflow(page);
    await confirm(page).click();
    await expect(page.locator('#sdRulesStatus')).toContainText('Backup failed');
    await page.locator('#sdRulesModes [data-mode="edit"]').click();
    await expect(page.locator('#sdRulesInput')).toHaveValue(draft);
    expect(state.reads('space_update_rules')).toEqual([]);
    expectClean(state);
});
