// #1482: Audit on the design system, on the real compiled bundle with synthetic data.
// Existing equivalents (searched: admin_audit_recent, #/audit, audit-view, views-audit):
// admin_visual_qa "F1 labels" keeps raw values and the one request per viewport;
// admin_single_login_portal_1593 keeps the browser-session operator gate;
// tests/js/admin_audit_state_runtime.mjs keeps the controller transitions. None covers
// the approved composition's states in both themes and three viewports, its keyboard
// order, 44px regions or the late-response/navigation guard in the DS presentation.
import { expect } from '@playwright/test';
import { test, routePortal, ORIGIN, configureViewport, evidence, VIEWPORTS } from './fixtures/portal-634.mjs';
import { PORTAL_BOOTSTRAP, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

// Product Designer decision (2026-11-07): the two literal filters use the DS code font. The
// catalogue comparison runs without that single rule, so every other property stays proved.
const LITERAL = ['#auditToolFilter', '#auditClientFilter'];
async function compareCatalogue(page, label, interaction, options) {
    await page.evaluate(ids => ids.forEach(id => document.querySelector(id).removeAttribute('data-audit-literal')), LITERAL);
    try {
        await compareDashboardDesignSystem(page, label, interaction, options);
    } finally {
        await page.evaluate(ids => ids.forEach(id => document.querySelector(id).setAttribute('data-audit-literal', '')), LITERAL);
    }
}

const at = minutes => new Date(Date.UTC(2026, 9, 29, 21, 40) - minutes * 60000).toISOString();
const ENTRIES = [
    { ts: at(1), event: 'admin_tool_call', tool: 'admin_audit_recent', arguments_keys: ['limit'], client: 'portal-admin', auth_type: 'token' },
    { ts: at(6), event: 'login_success', tool: null, arguments_keys: null, client: 'portal-admin', auth_type: 'token' },
    { ts: at(9), event: 'auth_rejected', tool: 'admin_list_tokens', arguments_keys: [], client: 'agent-reader', auth_type: 'token' },
    { ts: at(14), event: 'login_failed', tool: null, arguments_keys: null, client: null, auth_type: null },
    { ts: at(22), event: 'admin_tool_call', tool: 'admin_create_token', arguments_keys: ['name', 'permissions', 'allowed_spaces', 'expires_in_days', 'email', '+3 more'], client: 'orchestrator-agent', auth_type: 'bootstrap' },
    { ts: at(66), event: 'session_expired', tool: null, arguments_keys: null, client: 'portal-viewer', auth_type: 'token' },
    { ts: null, event: 'login_failed', tool: '<img src=x onerror=__portal634Xss=1>', arguments_keys: ['+0 more'], client: '', auth_type: 'token' },
];
const SCOPE_NOTE = 'Per-instance in-memory buffer: console and auth events only, since last restart, best-effort.';
const OK = { status: 'ok', entries: ENTRIES, total: 7, capacity: 500, scope_note: SCOPE_NOTE };
const SCOPE = [
    'This instance, since restart — console and auth events only, best-effort.',
    'MCP (/mcp) tool calls are not individually audited here.',
    'Argument values, including space identifiers, are deliberately not stored; labels may be clipped or redacted.',
];

async function setup(page, options = {}) {
    const state = await routePortal(page, options.permissions ? { permissions: options.permissions } : {});
    state.reply = () => OK;
    await page.route('**/api/tool', async route => {
        const req = route.request().postDataJSON();
        if (options.whoami && req.tool === 'system_whoami') { state.calls.push(req); return route.fulfill({ contentType: 'application/json', body: JSON.stringify(options.whoami) }); }
        if (req.tool !== 'admin_audit_recent') return route.fallback();
        state.calls.push(req);
        const body = await state.reply();
        if (body === 'abort') return route.abort('failed');
        return route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
    });
    return state;
}

const region = page => page.locator('[data-audit-presentation="design-system"]');
const results = page => region(page).locator('.hm-audit-body');

async function open(page, theme, viewport) {
    await configureViewport(page, viewport);
    await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
    await page.goto(`${ORIGIN}/#/audit`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    await expect(page.locator('html')).toHaveAttribute('data-hm-screen', 'access');
    await expect(region(page).getByRole('heading', { level: 1, name: 'Audit', exact: true })).toBeVisible();
}

// What every state keeps: the scope banner, no legacy presentation, the shell theme, no page scroll.
async function expectFrame(page, theme) {
    const audit = region(page);
    await expect(audit.locator('[data-slot="banner"]').first()).toContainText('In-memory audit scope');
    for (const line of SCOPE) await expect(audit.locator('.hm-audit-scope')).toContainText(line);
    await expect(page.locator('.audit-view, #content :is(.form-input, .btn, .pill, [class*="audit-"]:not([class*="hm-audit"]))')).toHaveCount(0);
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

async function capture(page, state, info, name, viewport, theme) {
    await page.evaluate(async () => { await document.fonts.ready; });
    await evidence(page, state, info, `audit-${name}-${viewport.name}-${theme}`, viewport);
}

for (const viewport of VIEWPORTS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`audit ${viewport.name} ${theme}: loaded, filters, states and refresh`, async ({ page }, info) => {
        const state = await setup(page);
        await open(page, theme, viewport);
        const audit = region(page);
        await expectFrame(page, theme);

        // Loaded: the approved card, metadata, six columns and tones; absent values are "Not recorded".
        await expect(audit.locator('[data-slot="card"]')).toContainText('Events');
        await expect(audit).toContainText('Newest first, as returned by this instance. Filters apply to the fetched events.');
        await expect(audit.locator('.hm-audit-label')).toHaveText(['Event type', 'Requested tool', 'Client', 'Server scope note']);
        await expect(audit.locator('.hm-audit-meta')).toHaveText(/7 visible of 7 fetched\s*Server returned 7; ring capacity 500/);
        const table = audit.getByRole('table', { name: 'Audit events' });
        await expect(table.getByRole('columnheader')).toHaveText(['Time', 'Event', 'Requested tool', 'Argument keys', 'Client', 'Auth type']);
        await expect(table.locator('tbody tr')).toHaveCount(ENTRIES.length);
        await expect(table.locator('[data-status]')).toHaveText(['admin_tool_call', 'login_success', 'auth_rejected', 'login_failed', 'admin_tool_call', 'session_expired', 'login_failed']);
        expect(await table.locator('[data-status]').evaluateAll(nodes => nodes.map(node => node.dataset.status)))
            .toEqual(['neutral', 'success', 'danger', 'danger', 'neutral', 'warning', 'danger']);
        const failed = table.locator('tbody tr').nth(3);
        await expect(failed.getByLabel('Not recorded')).toHaveCount(4);
        await expect(failed.getByLabel('Not recorded').first()).toHaveText('—');
        await expect(table.locator('tbody tr').nth(2)).toContainText('No keys');
        const created = table.locator('tbody tr').nth(4);
        await expect(created.locator('[data-slot="badge"]')).toHaveText(['name', 'permissions', 'allowed_spaces', 'expires_in_days', 'email']);
        await expect(created.locator('.hm-audit-overflow')).toHaveText('+3 more');
        // A malformed marker stays a key; markup in a value stays text; an absent time is "Not recorded".
        const hostile = table.locator('tbody tr').nth(6);
        await expect(hostile.locator('[data-slot="badge"]')).toHaveText('+0 more');
        await expect(hostile).toContainText('<img src=x onerror=');
        await expect(hostile.locator('td').first().getByLabel('Not recorded')).toHaveText('—');
        await expect(hostile.locator('td').nth(4).getByLabel('Not recorded')).toHaveText('—');
        await expect(audit.locator('.hm-audit-note')).toContainText(SCOPE_NOTE);
        // Identifiers and lozenges never break mid-word; the table scrolls inside its card.
        expect(await table.locator('.hm-audit-code, .hm-audit-time').evaluateAll(nodes => nodes.every(node => getComputedStyle(node).whiteSpace === 'nowrap'))).toBe(true);
        // Event lozenges keep the catalogue's white-space and still render on one line.
        expect(new Set(await table.locator('[data-slot="lozenge"]').evaluateAll(nodes => nodes.map(node => Math.round(node.getBoundingClientRect().height)))).size).toBe(1);
        if (viewport.name === 'mobile') expect(await audit.locator('.hm-audit-table').evaluate(wrapper => {
            // The DS table container or this wrapper: whichever scrolls, it is inside the card.
            const scrollers = [wrapper, ...wrapper.querySelectorAll('*')].filter(node => ['auto', 'scroll'].includes(getComputedStyle(node).overflowX));
            return scrollers.some(node => node.scrollWidth > node.clientWidth) && wrapper.closest('[data-slot="card"]') !== null;
        })).toBe(true);
        expect(await smallTouchTargets(page, '.hm-audit :is(button, [data-slot="select-trigger"], [data-slot="input-control"])')).toEqual([]);
        // Dashboard reference gate: every catalogue node keeps its paint, size and properties.
        const catalogue = { selector: '#auditPage .hm-coss', screen: 'access', minimumNodes: 40 };
        // The literal filters take the code font of the table's identifiers, and nothing else differs.
        const code = await table.locator('.hm-audit-code').first().evaluate(node => [getComputedStyle(node).fontFamily, getComputedStyle(node).fontSize]);
        expect(await audit.locator('[data-audit-literal]').evaluateAll(nodes => nodes.map(node => [node.id, getComputedStyle(node).fontFamily, getComputedStyle(node).fontSize])))
            .toEqual(LITERAL.map(id => [id.slice(1), ...code]));
        await compareCatalogue(page, `1482-loaded-${viewport.name}-${theme}`, null, catalogue);
        await compareCatalogue(page, `1482-focus-${viewport.name}-${theme}`, { kind: 'focus', target: '#auditToolFilter' }, catalogue);
        await page.evaluate(() => document.activeElement?.blur());
        await capture(page, state, info, 'loaded', viewport, theme);

        // Keyboard order: Refresh, Event type, Requested tool, Client.
        const refresh = audit.getByRole('button', { name: 'Refresh', exact: true });
        await refresh.focus();
        await page.keyboard.press('Tab');
        await expect(audit.getByRole('combobox', { name: 'Event type' })).toBeFocused();
        await page.keyboard.press('Tab');
        await expect(audit.getByLabel('Requested tool')).toBeFocused();
        await page.keyboard.press('Tab');
        await expect(audit.getByLabel('Client')).toBeFocused();

        // Filters are local, literal and case-insensitive; they never send a request.
        await audit.getByLabel('Requested tool').fill('ADMIN_create');
        await expect(table.locator('tbody tr')).toHaveCount(1);
        await expect(audit.locator('.hm-audit-meta')).toContainText('1 visible of 7 fetched');
        await audit.getByLabel('Requested tool').fill('.*');
        await expect(audit.getByRole('heading', { name: 'No events match these filters' })).toBeVisible();
        await expect(audit).toContainText('Change the event, requested tool, or client filter.');
        await capture(page, state, info, 'no-match', viewport, theme);
        await audit.getByLabel('Requested tool').fill('');
        await audit.getByRole('combobox', { name: 'Event type' }).click();
        await expect(page.getByRole('option')).toHaveText(['All event types', 'admin_tool_call', 'login_success', 'login_failed', 'auth_rejected']);
        await page.getByRole('option', { name: 'login_failed', exact: true }).click();
        await expect(audit.locator('.hm-audit-meta')).toContainText('2 visible of 7 fetched');
        await audit.getByLabel('Client').fill('PORTAL');
        await expect(audit.locator('.hm-audit-meta')).toContainText('0 visible of 7 fetched');
        await audit.getByLabel('Client').fill('');
        expect(state.reads('admin_audit_recent')).toHaveLength(1);

        // Loading: Refresh is disabled until the reply; the filters stay editable.
        let release;
        state.reply = () => new Promise(resolve => { release = resolve; });
        await refresh.click();
        await expect(refresh).toBeDisabled();
        await expect(audit.getByRole('status').filter({ hasText: 'Loading audit events…' })).toBeVisible();
        await expect(audit.locator('table')).toHaveCount(0);
        await expect(audit.getByLabel('Client')).toBeEditable();
        await compareCatalogue(page, `1482-loading-${viewport.name}-${theme}`, null, { ...catalogue, minimumNodes: 5 });
        await capture(page, state, info, 'loading', viewport, theme);
        release({ status: 'ok', entries: [], total: 0, capacity: 500, scope_note: SCOPE_NOTE });
        await expect(audit.getByRole('heading', { name: 'No events recorded since last restart' })).toBeVisible();
        await expect(audit).toContainText('A manual refresh reads this instance again.');
        await expect(audit.locator('.hm-audit-meta')).toContainText('0 visible of 0 fetched');
        await expect(refresh).toBeEnabled();
        await capture(page, state, info, 'empty', viewport, theme);

        // Errors and sentinels: the server's words, no stale payload.
        for (const [name, reply, title, message] of [
            ['error', { status: 'error', message: 'backend unavailable' }, "Couldn't load audit events", 'backend unavailable'],
            ['error-entries', { status: 'ok', total: 1 }, "Couldn't load audit events", 'The audit response did not include an entries list.'],
            ['error-thrown', 'abort', "Couldn't load audit events", ''],
            ['unavailable', { status: 'rate_limited', message: 'Too many requests. Wait a moment, then refresh.' }, 'Audit unavailable', 'Too many requests. Wait a moment, then refresh.'],
        ]) {
            state.reply = () => reply;
            await refresh.click();
            const banner = results(page).locator('[data-slot="banner"]');
            await expect(banner).toContainText(title);
            if (message) await expect(banner).toContainText(message);
            await expect(audit.locator('table, .hm-audit-meta, .hm-audit-note')).toHaveCount(0);
            if (name === 'error' || name === 'unavailable') {
                await compareCatalogue(page, `1482-${name}-${viewport.name}-${theme}`, null, { ...catalogue, minimumNodes: 5 });
                await capture(page, state, info, name, viewport, theme);
            }
        }
        expect(state.reads('admin_audit_recent').map(call => call.arguments)).toEqual(Array(6).fill({ limit: 500 }));
        expect(state.reads('admin_audit_recent').every(call => call.tool === 'admin_audit_recent')).toBe(true);
    });

    for (const [name, options, message] of [
        ['non-admin', { permissions: ['read', 'write', 'manage'] }, 'Requires admin permission'],
        ['missing-identity', { whoami: { status: 'ok' } }, 'Identity unavailable.'],
    ]) test(`audit ${viewport.name} ${theme}: ${name} sends no request`, async ({ page }, info) => {
        const state = await setup(page, options);
        await open(page, theme, viewport);
        await expectFrame(page, theme);
        const audit = region(page);
        await expect(audit.locator('[data-slot="banner"]').nth(1)).toContainText('Not available');
        await expect(audit.locator('[data-slot="banner"]').nth(1)).toContainText(message);
        await expect(audit.getByRole('button', { name: 'Refresh', exact: true })).toHaveCount(0);
        await expect(audit.locator('[data-slot="card"]')).toHaveCount(0);
        await capture(page, state, info, name, viewport, theme);
        expect(state.reads('admin_audit_recent')).toHaveLength(0);
    });
}

test('audit: a late reply after navigation paints nothing and leaves no audit model', async ({ page }) => {
    const state = await setup(page);
    let release;
    state.reply = () => new Promise(resolve => { release = resolve; });
    await open(page, 'light', VIEWPORTS[0]);
    await expect.poll(() => state.reads('admin_audit_recent').length).toBe(1);
    await page.evaluate(() => { location.hash = '#/dashboard'; });
    await expect(page.locator('h1')).toHaveText('Home');
    await expect(region(page)).toHaveCount(0);
    release(OK);
    await page.waitForTimeout(200);
    await expect(page.locator('#content')).not.toContainText('admin_tool_call');
    await expect(region(page)).toHaveCount(0);
    state.reply = () => OK;
    await page.evaluate(() => { location.hash = '#/audit'; });
    await expect(region(page).locator('.hm-audit-meta')).toContainText('7 visible of 7 fetched');
    expect(state.reads('admin_audit_recent')).toHaveLength(2);
    expect(state.errors).toEqual([]);
    expect(state.unexpected).toEqual([]);
});
