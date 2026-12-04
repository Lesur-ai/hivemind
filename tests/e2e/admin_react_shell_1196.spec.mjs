import { playwrightTimeout } from './timeout-budget.mjs';
import {smallTouchTargets, signInFocus, TOKEN_SIGN_IN_TEXT} from './fixtures/portal-entry.mjs';
import {harness, id, session} from './fixtures/single-login-1593.mjs';
import {compareDashboardDesignSystem, SHELL_AUDIT} from './fixtures/dashboard-design-system.mjs';
// #1196 React shell entry (admin-react.html + the classic legacy scripts +
// static/portal/shell.js) on the synthetic Portal API. The route-level
// oracles of every legacy route run against this entry with
// HM_PORTAL_ENTRY=react; this file owns the shell-level contract only.
// Contract: DESIGN/hivemind/ADMIN_REACT_SHELL.md.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { expectKnownDefect } from './fixtures/known-defect.mjs';

// A DS toast slides in from below the viewport and the mobile drawer from the
// left. Hit tests taken while they move measure a position the surface never
// rests at (#3073): wait until the surface stands at its resting place,
// with no transform left and no animation or transition running inside it.
// The transform condition also covers the frame before the transition starts,
// when the surface still carries its starting offset and runs no animation.
const atRest = locator => expect.poll(() => locator.evaluate(node => node.getAnimations({ subtree: true }).length === 0
    && new DOMMatrixReadOnly(getComputedStyle(node).transform).isIdentity)).toBe(true);

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
// Read-only tools a shell boot and plain navigation may call; anything else
// would be a mutation submitted without a user action.
const READS = new Set(['system_health', 'system_whoami', 'space_list', 'space_info', 'bank_consolidation_queues',
    'space_activity_summary', 'space_activity_operations', 'live_read', 'bank_list', 'bank_read',
    'graph_status', 'admin_list_tokens', 'admin_audit_recent', 'backup_list', 'space_rules',
    'bank_stale_spaces', 'long_document_list', 'long_ingest_list', 'admin_list_agents',
    // #1874: #/spaces/:id/backups opens Space Settings, whose effective-ontology and pending-capture reads are reads.
    'ontology_get', 'long_pending_list',
    // #1460/#1560 Home hourly activity; _READ in src/live_mem/tools/exposure.py.
    'space_hourly_summaries']);

// The synthetic server owns timestamps, as the Core heartbeat does.
const heartbeat = (value = {}) => ({checked_at: new Date().toISOString(), expires_at: new Date(Date.now()+3600000).toISOString(), freshness:'fresh', ...value});

// Serves the React entry at / whatever HM_PORTAL_ENTRY says, plus
// optional cookie-session and login behavior on top of the synthetic API.
async function reactPortal(page, { session = true, login, options = {} } = {}) {
    const state = await routePortal(page, options);
    state.requests = [];
    state.logins = [];
    page.on('request', request => state.requests.push(new URL(request.url()).pathname));
    await page.route(`${ORIGIN}/`, route => route.fulfill({ status: 200, contentType: 'text/html', body: ENTRY }));
    if (!session) {
        await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, contentType: 'application/json', body: '{}' }));
    }
    await page.route(`${ORIGIN}/api/login`, async route => {
        const body = route.request().postDataJSON();
        state.logins.push(body);
        if (login) return login(route, body);
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok' }) });
    });
    return state;
}

// What an authenticated deployment serves the card: one provider and no session,
// so local sign-in and the provider button are both offered (#3123).
const signInMethods = async page => {
    await page.route(`${ORIGIN}/api/auth17/browser/providers`, route => route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ providers: [{ connection_id: id(6), issuer: 'https://accounts.google.com' }] }) }));
    await page.route(`${ORIGIN}/api/auth17/browser/session`, route => route.fulfill({ status: 403, contentType: 'application/json',
        body: JSON.stringify({ error: 'browser_auth_refused' }) }));
};

const signedIn = async page => {
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
};
const routeViews = page => page.evaluate(() => HivemindLegacyHost.activeMounts()
    .filter(mount => mount.kind === 'route').map(mount => mount.view));
const navNames = page => page.locator('a[data-nav]').evaluateAll(links => links.map(link => link.dataset.nav));

test('exactly one bootstrap: the React shell owns the document and the old shell never loads', async ({ page }) => {
    const state = await reactPortal(page);
    await signedIn(page);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(state.requests.filter(p => p.endsWith('/admin-app.js'))).toEqual([]);
    const second = await page.evaluate(() => [HivemindLegacyHost.selectBootstrap('legacy-shell'), HivemindLegacyHost.selectBootstrap('react-shell')]);
    expect(second).toEqual([false, false]);
    // Shell globals other scripts consume are the React shell's.
    expect(await page.evaluate(() => [typeof showLogin, typeof renderIdentityBlock, meshIsAvailable()])).toEqual(['function', 'function', false]);
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    expect(state.errors).toEqual([]);
});

test('a refused bootstrap boots nothing (fail closed)', async ({ page }) => {
    const state = await reactPortal(page);
    await page.route(`${ORIGIN}/`, route => route.fulfill({ status: 200, contentType: 'text/html',
        body: ENTRY.replace('data-hm-shell="react"', 'data-hm-shell="legacy"') }));
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveText('The Portal could not start. Reload the page.');
    expect(await page.evaluate(() => HivemindLegacyHost.bootstrapOwner())).toBe(null);
    expect(state.calls).toEqual([]);
    expect(await page.locator('#content').count()).toBe(0);
});

// #3123: people sign in with their own account; agent tokens are for MCP clients
// and the CLI. The card has no token form and promises no token session, and
// signing in never posts to /api/login. (The token form's validation, errors,
// pending label and stale-login race went with it.)
test('the sign-in card offers no agent-token sign-in', async ({ page }) => {
    const state = await reactPortal(page, { session: false });
    await page.goto(`${ORIGIN}/#/spaces`);
    const overlay = page.locator('#loginOverlay');
    await expect(overlay).not.toHaveClass(/hidden/);
    await expect(overlay.locator('.hm-shell-wordmark')).toHaveCSS('font-family', /Newsreader/);
    await expect(overlay.locator('.hm-shell-wordmark')).toHaveCSS('font-weight', '500');
    await expect(overlay.locator('.hm-shell-login-brand img')).toHaveAttribute('src', '/static/img/hivemind-mark.svg');
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => [...document.fonts].some(face => face.family === 'Newsreader' && face.status === 'loaded'))).toBe(true);
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    expect(await page.locator('#portalShellRoot').evaluate(node => node.inert)).toBe(true);
    // The fixture's identity service is unavailable: the card says so, without offering a token instead.
    await expect(overlay.getByText('Hivemind could not load the sign-in options. Retry in a moment.')).toBeVisible();
    await expect(page.locator('#loginToken, #loginBtn, label[for="loginToken"]')).toHaveCount(0);
    await expect(overlay).not.toContainText(TOKEN_SIGN_IN_TEXT);
    await expect(page.locator('#loginError')).toHaveAttribute('role', 'alert');
    await expect(page.locator('#loginStatus')).toHaveAttribute('role', 'status');
    await expect(page.locator('#loginStatus')).toBeEmpty();
    expect(state.logins).toEqual([]);
    expect(state.requests.filter(p => p === '/api/login')).toEqual([]);
});

// The boot oracles of the removed token sign-in, on the boot path that stays: a
// session the startup probe finds (local mode, or the synthetic API here).
test('a session found at startup keeps its deep link and boots once', async ({ page }) => {
    const state = await reactPortal(page);
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
    expect(await page.locator('#portalShellRoot').evaluate(node => node.inert)).toBe(false);
    await expect.poll(() => routeViews(page)).toEqual(['spaces']);
    expect(state.reads('system_whoami')).toHaveLength(1);
    // #804: the new session reads the shared, cached heartbeat once (a cache
    // read, never a dependency probe); nothing else reads it on entry.
    await expect.poll(() => state.reads('system_health').length).toBe(1);
});

test('the session-ended signal flips synchronously inside showLogin', async ({ page }) => {
    await reactPortal(page);
    await signedIn(page);
    const observed = await page.evaluate(() => {
        const overlay = document.getElementById('loginOverlay');
        const before = overlay.classList.contains('hidden');
        const generation = currentSessionGeneration();
        showLogin('Session expired.');
        return { before, after: overlay.classList.contains('hidden'), advanced: currentSessionGeneration() > generation,
            mounts: HivemindLegacyHost.activeMounts().length, identity: HivemindLegacyHost.session.identity() };
    });
    expect(observed).toEqual({ before: true, after: false, advanced: true, mounts: 0, identity: {} });
    await expect(page.locator('#loginError')).toHaveText('Session expired.');
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
});

test('focus containment stays on the login surface when its controls are disabled', async ({ page }) => {
    await reactPortal(page, { session: false });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect.poll(() => signInFocus(page)).toBe('deliberate');
    await page.evaluate(() => {
        // #1572: an unavailable identity API shows a visible Retry; every control of the card is disabled.
        document.querySelectorAll('#loginOverlay :is(button, input)').forEach(control => { control.disabled = true; });
    });
    // No control is left: the host's containment falls back to the surface itself.
    for (let step = 0; step < 3; step += 1) {
        await page.keyboard.press('Tab');
        expect(await page.evaluate(() => document.activeElement?.id)).toBe('loginOverlay');
    }
});

test('logout invalidates and wipes before the request, and keeps login locked until it ends', async ({ page }) => {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await reactPortal(page);
    await page.route(`${ORIGIN}/api/logout`, async route => { await gate; return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' }); });
    await signedIn(page);
    await page.evaluate(() => { location.hash = '#/spaces/demo/consolidation'; });
    await expect.poll(() => routeViews(page)).toEqual(['space-detail']);
    await page.evaluate(() => showToast('error', 'Sensitive synthetic notice'));
    await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Sensitive synthetic notice');
    await page.evaluate(() => showModal('Pending', '<p>pending</p>', 'Confirm', () => new Promise(() => {})));
    await page.locator('#modalConfirmBtn').click();
    // The legacy dialog is the only focus surface, so sign out programmatically
    // as a session owner would on expiry; the button path is covered below.
    await page.evaluate(() => document.getElementById('logoutBtn').click());
    await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
    expect(await page.evaluate(() => HivemindLegacyHost.activeMounts().length)).toBe(0);
    expect(await page.locator('#adminModal').count()).toBe(0);
    await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
    // The sign-in stays locked while the cookie is being cleared, and the card says why.
    const locked = () => page.evaluate(() => HivemindLegacyHost.session.cookieMutationPending());
    expect(await locked()).toBe(true);
    await expect(page.locator('#loginStatus')).toHaveText(/Signing out/);
    expect(await page.evaluate(() => PortalRefresh.state().enabled)).toBe(false);
    release();
    await expect.poll(locked).toBe(false);
    await expect(page.locator('#loginStatus')).toBeEmpty();
    expect(state.errors).toEqual([]);
});

test('navigation follows the old shell rules for admin, read-only and unsettled sessions', async ({ page }) => {
    let releaseWhoami;
    const whoami = new Promise(resolve => { releaseWhoami = resolve; });
    const state = await reactPortal(page);
    await page.route(`${ORIGIN}/api/tool`, async route => {
        if (route.request().postDataJSON().tool === 'system_whoami') await whoami;
        return route.fallback();
    });
    await page.goto(`${ORIGIN}/#/dashboard`);
    // Until the identity settles only the entries every session keeps exist.
    await expect.poll(() => navNames(page)).toEqual(['dashboard', 'spaces']);
    releaseWhoami();
    // #1740: legacy token administration is gone, so a token administrator has no Identity entry.
    // #2118: Operations and Backups live in each space; Platform Ops keeps the deployment-wide destinations.
    await expect.poll(() => navNames(page)).toEqual(['dashboard', 'spaces', 'consolidation', 'audit', 'analytics', 'configuration', 'maintenance']);
    // #804 retired the manual check: an admin keeps only the shared health indicator.
    await expect(page.locator('#portalHealth')).toBeVisible();
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    await expect(page.locator('#portalReadOnlyBadge')).toHaveCount(0);
    await expect(page.locator('a[data-nav="dashboard"]')).toHaveAttribute('aria-current', 'page');
    await page.locator('a[data-nav="spaces"]').click();
    await expect(page.locator('a[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#content')).toBeFocused();
    await page.evaluate(() => { location.hash = '#/spaces/demo/backups'; });
    await expect(page.locator('a[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
    await page.evaluate(() => { location.hash = '#/operator/maintenance'; });
    await expect(page.locator('a[data-nav="maintenance"]')).toHaveAttribute('aria-current', 'page');
    // #2118: an old Operations bookmark opens the Spaces list, never a deployment-wide page.
    await page.evaluate(() => { location.hash = '#/operator/operations'; });
    await expect(page).toHaveURL(/#\/spaces$/);
    await expect(page.locator('a[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
    expect(state.calls.map(call => call.tool).filter(tool => !READS.has(tool))).toEqual([]);
});

test('a read-only session keeps Dashboard, Spaces and Analytics only, with the read-only badge', async ({ page }) => {
    const state = await reactPortal(page, { options: { permissions: ['read'] } });
    await page.route(`${ORIGIN}/health`, route => route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify(heartbeat({ status: 'healthy', services: {
            s3: { status: 'ok', bucket: 'qa-public-read-only', latency_ms: 12 },
            llmaas: { status: 'ok', chat: { status: 'ok', configured: true, connectivity: 'reachable', model_available: true, latency_ms: 15 },
                embedding: { status: 'ok', configured: true, connectivity: 'reachable', model_available: true, latency_ms: 16 } },
        } })) }));
    await page.goto(`${ORIGIN}/#/operator/configuration`);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
    await expect(page.locator('#portalReadOnlyBadge')).toContainText('Read only');
    // #2118: a read-only session is not an operator: no Platform Ops entry at all.
    await expect.poll(() => navNames(page)).toEqual(['dashboard', 'spaces', 'analytics']);
    await expect(page.locator('#sidebarNavOperator a')).toHaveCount(0);
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    // The host router sends a non-operator Home from every Platform Ops screen...
    await expect(page).toHaveURL(/#\/dashboard$/);
    // ...and from the bare Operator route.
    await page.evaluate(() => { location.hash = '#/operator'; });
    await expect(page).toHaveURL(/#\/dashboard$/);
    // The shared service heartbeat stays readable on hover for a non-operator.
    await page.locator('#portalHealthDetails').hover();
    const preview = page.locator('[data-slot="preview-card-popup"]');
    await expect(preview).toContainText('Last check');
    await expect(preview).not.toContainText('Model unavailable');
    await expect(preview).not.toContainText('Provider unavailable');
    await expect(preview).not.toContainText('Check services');
    await expect(preview.locator('section').filter({ hasText: 'Chat' })).toContainText('Available');
    await expect(preview.locator('section').filter({ hasText: 'Embedding' })).toContainText('16 ms');
    expect(state.reads('system_health')).toHaveLength(0);
    expect(state.calls.map(call => call.tool).filter(tool => !READS.has(tool))).toEqual([]);
});

test('a read-only session at 390x844 lists Dashboard, Spaces and Analytics only in the drawer', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const state = await reactPortal(page, { options: { permissions: ['read'] } });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    await expect(page.locator('#portalReadOnlyBadge')).toContainText('Read only');
    await page.getByRole('button', { name: 'Menu', exact: true }).click();
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
    await expect.poll(() => navNames(page)).toEqual(['dashboard', 'spaces', 'analytics']);
    await expect(page.locator('#sidebarNavOperator a')).toHaveCount(0);
    expect(state.calls.map(call => call.tool).filter(tool => !READS.has(tool))).toEqual([]);
});

test('Mesh navigation appears only after the admin availability probe succeeds', async ({ page }) => {
    await reactPortal(page);
    await page.route(`${ORIGIN}/api/admin/mesh/availability`, route => route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok","available":true}' }));
    await page.addInitScript(() => document.addEventListener('admin:mesh-availability', event => { window.__meshEvents = [...(window.__meshEvents || []), event.detail]; }));
    await signedIn(page);
    await expect.poll(() => page.evaluate(() => window.__meshEvents)).toEqual([{ available: true }]);
    await expect.poll(() => navNames(page)).toContain('mesh');
    expect(await page.evaluate(() => meshIsAvailable())).toBe(true);
    await page.evaluate(() => { location.hash = '#/mesh/join/invitation'; });
    await expect(page.locator('a[data-nav="mesh"]')).toHaveAttribute('aria-current', 'page');
    await page.evaluate(() => showToast('warn', 'Mesh notice'));
    await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Mesh notice');
    await expect(page.locator('#toastStack .toast')).toHaveCount(0);
    await page.locator('[data-slot="toast-close"]').click();
    await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    for (const hash of ['#/mesh', '#/mesh/demo']) {
        await page.evaluate(target => { location.hash = target; }, hash);
        await expect.poll(() => page.evaluate(() => AdminRouter.current().raw)).toBe(hash.slice(1));
        await page.evaluate(() => showToast('warn', 'Mesh notice'));
        await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Mesh notice');
        await expect(page.locator('#toastStack .toast')).toHaveCount(0);
        await expect(page.locator('#adminModal')).toHaveCount(0);
        await page.locator('[data-slot="toast-close"]').click();
        await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
    }
});

test('shared health is read automatically with view auto-refresh off and hover stays read-only', async ({ page }) => {
    const state = await reactPortal(page);
    await page.clock.install();
    await signedIn(page);
    await expect.poll(() => state.reads('system_health').length).toBe(1);
    await expect(page.locator('#portalCheckServices')).toHaveCount(0);
    await expect(page.getByRole('button', {name:'Check again'})).toHaveCount(0);
    const publicReads = state.healthReads;
    const dataReads = state.reads('space_list').length;
    await page.locator('#portalHealthDetails').hover();
    await expect(page.locator('[data-slot="preview-card-popup"]')).toBeVisible();
    expect(state.reads('system_health')).toHaveLength(1);
    await page.clock.runFor(30000);
    await expect.poll(() => state.reads('system_health').length).toBe(2);
    expect(state.reads('space_list')).toHaveLength(dataReads);
    expect(state.healthReads).toBe(publicReads);
    for (const hash of ['#/spaces', '#/spaces/demo/rules', '#/audit']) {
        await page.evaluate(target => { location.hash = target; }, hash);
        await expect.poll(() => page.evaluate(() => AdminRouter.current().raw)).toBe(hash.slice(1));
    }
    expect(state.reads('system_health')).toHaveLength(2);
    await page.locator('#portalRefresh').click();
    await expect.poll(() => state.reads('system_health').length).toBe(3);
});

test('#804 shared heartbeat preview preserves keyboard, latency, identity and failure semantics', async ({ page }) => {
    await reactPortal(page);
    await page.clock.install();
    const hostile = '<img src=x onerror="window.__health804=1">';
    let reads = 0, gate = Promise.resolve();
    const available = { status:'healthy', services:{s3:{status:'ok',bucket:'qa-bucket',latency_ms:0},
        llmaas:{status:'ok',chat:{status:'ok',configured:true,provider_id:'openai',configured_model:hostile,latency_ms:14},
            embedding:{status:'warning',configured:true,provider_id:'ollama',configured_model:'qa-embedding',expected_dimensions:1024,latency_ms:31}}}};
    let answer = heartbeat(available);
    await page.route(`${ORIGIN}/api/tool`, async route => {
        if (route.request().postDataJSON().tool !== 'system_health') return route.fallback();
        reads++;
        await gate;
        return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(answer)});
    });
    await signedIn(page);
    const trigger = page.locator('#portalHealthDetails');
    const panel = page.locator('[data-slot="preview-card-popup"]');
    await expect(trigger).toHaveAccessibleName(/Storage.*Inference healthy.*Service health details/);
    await page.locator('#sidebarMenuToggle button').focus();
    await page.keyboard.press('Tab');
    await expect(trigger).toBeFocused(); await expect(panel).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(trigger).toBeFocused(); await expect(panel).toHaveCount(0);
    await page.locator('#sidebarMenuToggle button').focus(); await page.keyboard.press('Tab');
    await expect(panel).toBeVisible(); await page.keyboard.press('Escape');
    await page.locator('#portalRefresh').focus(); await trigger.hover();
    await expect(panel).toContainText(hostile);
    await expect(panel).toContainText('qa-bucket'); await expect(panel).toContainText('0 ms');
    await expect(panel).toContainText('qa-embedding'); await expect(panel).toContainText('1,024 dimensions');
    await expect(panel).toContainText('ollama'); await expect(panel).toContainText('Warning');
    await expect(panel).toContainText('These times show how quickly each service responds to a health check.');
    expect(await panel.locator('img').count()).toBe(0);
    expect(await page.evaluate(() => window.__health804)).toBeUndefined();
    await panel.hover(); await expect(panel).toBeVisible(); expect(reads).toBe(1);
    // A later failed dependency replaces green, without a click or route reload.
    answer = heartbeat({...available,status:'unhealthy',services:{...available.services,s3:{status:'error',latency_ms:104}}});
    await page.clock.runFor(30000); await expect(panel).toContainText('104 ms');
    await expect(panel.locator('section').filter({hasText:'Storage'})).toContainText('Unavailable');
    await expect(panel).not.toContainText('0 ms');
    // Historical F4: not-configured roles cannot retain their model identities.
    answer = heartbeat({status:'degraded',services:{s3:{status:'ok'},llmaas:{status:'warning',
        chat:{status:'warning',configured:false,configured_model:hostile},embedding:{status:'warning',configured:false,configured_model:'qa-embedding'}}}});
    await page.clock.runFor(30000); await expect(panel).not.toContainText(hostile); await expect(panel).not.toContainText('qa-embedding');
    // Even an incorrectly retained green payload cannot turn expired data green.
    answer = heartbeat({...available,expires_at:new Date(Date.now()-1000).toISOString()});
    await page.clock.runFor(30000); await expect(panel).toContainText('Check expired');
    await expect(panel).not.toContainText('Available'); await expect(panel).not.toContainText('qa-bucket');
    await expect(page.locator('#portalHealth')).toContainText('Health stale');
    for (const failure of [{status:'rate_limited'}, null]) {
        answer = failure;
        await page.clock.runFor(30000); await expect(panel).toContainText('Health unavailable');
        await expect(panel).not.toContainText('qa-embedding'); await expect(panel).not.toContainText('Available');
        answer = heartbeat({...available,services:{...available.services,s3:{status:'ok',bucket:'qa-recovered',latency_ms:7}}});
        await page.clock.runFor(30000); await expect(panel).toContainText('qa-recovered'); await expect(panel).toContainText('7 ms');
        await expect(panel).not.toContainText('Check expired');
    }
    // R4-F2: a real browser AbortSignal bounds the authorized read. Hold it
    // past the server's actual 90s expiry, then observe timeout and recovery.
    const now = await page.evaluate(()=>Date.now());
    answer = heartbeat({...available,checked_at:new Date(now).toISOString(),expires_at:new Date(now+90000).toISOString()});
    await page.clock.runFor(30000); await expect(panel).toContainText('qa-bucket');
    let release; gate = new Promise(resolve=>{release=resolve;});
    await page.clock.runFor(120000);
    try {
        await expect(page.locator('#portalHealth')).toContainText('Health unavailable',{timeout:playwrightTimeout(15000)});
        await expect(page.locator('#portalHealth')).not.toContainText('healthy');
        await expect(panel).not.toContainText('Available');
    } finally { release(); }
    gate = Promise.resolve(); answer = heartbeat(available);
    await page.clock.runFor(30000); await expect(panel).toContainText('qa-bucket');

});

// Six executions qualify anonymous, authorized and expired previews against the
// same DS source; business behavior is owned by the scenario above.
for (const viewport of [{width:1440,height:900},{width:768,height:1024},{width:390,height:844}]) {
    for (const theme of ['light','dark']) {
        test(`#804 health preview composition ${viewport.width} ${theme}`, async ({page}) => {
            await page.setViewportSize(viewport); await page.emulateMedia({colorScheme:theme});
            const state = await reactPortal(page, {options:{permissions:['read']}});
            const publicValue = heartbeat({status:'healthy',services:{s3:{status:'ok',bucket:'hivemind-development',latency_ms:12.4},
                llmaas:{status:'ok',chat:{status:'ok',configured:true,latency_ms:134},embedding:{status:'ok',configured:true,latency_ms:29}}}});
            let value = publicValue, privateReads = 0;
            await page.route(`${ORIGIN}/health`, route => route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)}));
            await page.route(`${ORIGIN}/api/tool`, route => {
                if (route.request().postDataJSON().tool !== 'system_health') return route.fallback();
                privateReads++;
                return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(value)});
            });
            await page.goto(`${ORIGIN}/#/dashboard`);
            await expect.poll(()=>page.evaluate(()=>HivemindLegacyHost.session.identity().client_name)).toBe('qa-agent');
            const target = '#portalHealthDetails', panel = page.locator('[data-slot="preview-card-popup"]');
            async function capture(name) {
                await page.locator(target).hover(); await expect(panel).toBeVisible();
                const box = await panel.boundingBox();
                expect(box.x).toBeGreaterThanOrEqual(0); expect(box.x+box.width).toBeLessThanOrEqual(viewport.width);
                expect(box.y+box.height).toBeLessThanOrEqual(viewport.height);
                expect(await panel.evaluate(node=>node.scrollWidth<=node.clientWidth)).toBe(true);
                expect(await smallTouchTargets(page,target)).toEqual([]);
                await compareDashboardDesignSystem(page,`804-${name}-${viewport.width}-${theme}`,{kind:'hover',target},{...SHELL_AUDIT,minimum:20});
                if(process.env.HIVEMIND_QA1199_DS_DIR)await page.screenshot({path:path.join(process.env.HIVEMIND_QA1199_DS_DIR,`804-${name}-${viewport.width}-${theme}.png`)});
            }
            await capture('public'); await expect(panel).not.toContainText('Model unavailable');
            await expect(panel.locator('section').filter({hasText:'Embedding'})).toContainText('29 ms');
            expect(state.reads('system_health')).toHaveLength(0);
            await page.keyboard.press('Escape');
            // A fresh session with existing write admission receives safe identities
            // automatically. The browser never invents a new privilege.
            state.permissions = ['read','write'];
            value = heartbeat({...publicValue,services:{...publicValue.services,llmaas:{status:'ok',
                chat:{status:'ok',configured:true,provider_id:'openai',configured_model:'gpt-6-luna',latency_ms:134},
                embedding:{status:'ok',configured:true,provider_id:'ollama',configured_model:'qwen3-embedding:0.6b-with-a-long-profile-name-to-verify-wrapping',expected_dimensions:1024,latency_ms:29}}}});
            // #3123: no token opens a second session in this document; the next session starts on reload.
            await page.reload();
            await expect.poll(()=>page.evaluate(()=>HivemindLegacyHost.session.identity().client_name)).toBe('qa-agent');
            await expect.poll(()=>privateReads).toBe(1);
            await capture('preview'); await expect(panel).toContainText('qwen3-embedding'); await expect(panel).toContainText('1,024 dimensions');
            await page.keyboard.press('Escape');
            value = heartbeat({...value,freshness:'stale'});
            await page.locator('#portalRefresh').click(); await expect(page.locator('#portalHealth')).toContainText('Health stale');
            await capture('stale'); await expect(panel).toContainText('Check expired'); await expect(panel).not.toContainText('Available');
        });
    }
}

test('shared feedback owns notices and retired health controls stay absent on every operator route', async ({ page }) => {
    const state = await reactPortal(page);
    await signedIn(page);
    await page.evaluate(() => {
        window.__legacyFeedback = [];
        new MutationObserver(records => {
            for (const record of records) for (const node of record.addedNodes) {
                if (!(node instanceof Element)) continue;
                if (node.id === 'adminModal' || node.querySelector('#adminModal')) window.__legacyFeedback.push('modal');
                if ((record.target instanceof Element && record.target.closest('#toastStack') && (node.matches('.toast') || node.querySelector('.toast')))
                    || node.querySelector('#toastStack .toast')) window.__legacyFeedback.push('toast');
            }
        }).observe(document.body, { childList: true, subtree: true });
    });
    for (const hash of ['#/dashboard', '#/analytics', '#/spaces', '#/spaces/demo', '#/consolidation', '#/audit', '#/operator/configuration', '#/operator/maintenance']) {
        await page.evaluate(target => { location.hash = target; }, hash);
        await expect.poll(() => page.evaluate(() => AdminRouter.current().raw)).toBe(hash.slice(1));
        await page.evaluate(() => showToast('ok', 'Synthetic shared notice'));
        await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Synthetic shared notice');
        await expect(page.locator('#toastStack .toast')).toHaveCount(0);
        await page.locator('[data-slot="toast-close"]').click();
        await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
        await expect(page.locator('#portalCheckServices')).toHaveCount(0);
        await expect(page.getByRole('dialog', {name:'System health'})).toHaveCount(0);
    }
    expect(await page.evaluate(() => window.__legacyFeedback)).toEqual([]);
});

test('a mobile business dialog dismisses prior notices but shows new outcomes', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await reactPortal(page);
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect.poll(() => page.evaluate(() => HivemindLegacyHost.session.identity().client_name)).toBe('qa-agent');
    await page.evaluate(() => showToast('error', 'Persistent synthetic error'));
    await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Persistent synthetic error');
    await page.getByRole('button', { name: 'Create space', exact: true }).first().click();
    const dialog = page.getByRole('dialog', { name: 'Create space' });
    await expect(dialog).toBeVisible();
    await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
    await page.evaluate(() => showToast('error', 'Late synthetic error'));
    await expect(page.locator('[data-slot="toast-title"]').filter({ hasText: 'Late synthetic error' })).toBeVisible();
    await page.locator('[data-slot="toast-close"]').click();
    await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
    await dialog.getByRole('textbox', { name: 'Space ID' }).fill('synthetic');
    const create = dialog.getByRole('button', { name: 'Continue', exact: true });
    await expect(create).toBeEnabled();
    expect(await create.evaluate(el => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    })).toBe(true);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
});

// #3123: a second session in the same document now comes from the browser session
// (another person signed in elsewhere), not from a token sign-in.
test('an old heartbeat reply cannot overwrite or unlock the new session snapshot', async ({page}) => {
    const sessions = await harness(page, 'light', { session: session() });
    let releaseOld,releaseNew,requested=0,answered=0;
    const oldGate=new Promise(resolve=>{releaseOld=resolve;}),newGate=new Promise(resolve=>{releaseNew=resolve;});
    await page.route(`${ORIGIN}/api/tool`,async route=>{
        if(route.request().postDataJSON().tool!=='system_health')return route.fallback();
        const number=++requested; await(number===1?oldGate:newGate);
        await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(heartbeat({status:'healthy',services:{s3:{status:'ok'},llmaas:{status:'ok',chat:{status:'ok',configured_model:number===1?'old-session':'new-session'}}}}))});answered++;
    });
    await page.goto(`${ORIGIN}/`);
    await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
    await expect.poll(()=>requested).toBe(1);
    sessions.session = session({ user_id: id(9), email: 'other@example.org' });
    const visible = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await expect(async () => { await visible(); await expect(page.locator('#identityBlock')).toContainText('other@example.org', { timeout: 1000 }); }).toPass();
    await expect.poll(()=>requested).toBe(2);
    releaseOld();await expect.poll(()=>answered).toBe(1);
    await page.locator('#portalHealthDetails').hover();const panel=page.locator('[data-slot="preview-card-popup"]');
    await expect(panel).not.toContainText('old-session');await expect(page.locator('#portalHealth')).not.toContainText('healthy');
    releaseNew();await expect(panel).toContainText('new-session');await expect(panel).not.toContainText('old-session');
    await expect(page.getByRole('dialog',{name:'System health'})).toHaveCount(0);
});

test('consolidation launcher refusals use the shared dialog', async ({ page }) => {
    await reactPortal(page);
    await signedIn(page);
    for (const [permissions, message] of [[['read'], 'Write permission is required.'], [['write'], 'No accessible spaces loaded. Refresh to try again.']]) {
        await page.evaluate(permissions => openConsolidationLauncher({ spaces: [], ctx: {
            identity: { client_name: 'qa-agent', permissions }, epoch: AdminRouter.epoch,
            sessionGeneration: currentSessionGeneration(),
        } }), permissions);
        const dialog = page.getByRole('dialog', { name: 'Start a consolidation' });
        await expect(dialog).toContainText(message);
        await expect(page.locator('#adminModal:visible')).toHaveCount(0);
        await dialog.getByRole('button', { name: 'Close', exact: true }).last().click();
    }
});

test('route admission and mount failures use the shared DS error presentation', async ({ page }) => {
    const state = await reactPortal(page);
    await signedIn(page);
    await page.evaluate(() => {
        const get = AdminViews.get;
        AdminViews.get = name => name === 'audit' ? null : name === 'configuration'
            ? (...args) => { window.__failedMount = args[2].mount; get(name)(...args); throw new Error('synthetic'); } : get(name);
        location.hash = '#/audit';
    });
    await expect(page.locator('#content [data-slot="banner"]')).toContainText('This view is not available in this build.');
    await page.evaluate(() => { location.hash = '#/operator/configuration'; });
    await expect(page.locator('#content [data-slot="banner"]')).toContainText("Couldn't load this view");
    expect(await page.evaluate(() => [window.__failedMount.disposed, window.__failedMount.signal.aborted, window.__failedMount.isCurrent()])).toEqual([true, true, false]);
    await page.evaluate(() => { location.hash = '#/not-a-supported-route'; });
    await expect(page).toHaveURL(/#\/dashboard$/);
    const reads = state.reads('space_info').length;
    await page.evaluate(() => { location.hash = '#/spaces/invalid%2Fspace'; });
    await expect(page.locator('#content [data-slot="banner"]')).toContainText('Invalid space id');
    expect(state.reads('space_info')).toHaveLength(reads);
    expect(state.errors).toEqual([]);
});

test('a blocked identity renders the actual server reason as inert DS text', async ({ page }) => {
    await reactPortal(page);
    await page.route(`${ORIGIN}/api/tool`, route => {
        if (route.request().postDataJSON().tool !== 'system_whoami') return route.fallback();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'rate_limited', message: '<img src=x onerror="window.__blockedXss=1">' }) });
    });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#content [data-slot="banner"]')).toContainText('<img src=x onerror="window.__blockedXss=1">');
    expect(await page.evaluate(() => window.__blockedXss)).toBeUndefined();
    await expect(page.locator('#content img')).toHaveCount(0);
    await page.evaluate(() => showLogin('Session expired.'));
    await expect(page.locator('#loginError')).toHaveText('Session expired.');
    await expect(page.locator('#content [data-slot="banner"]')).toHaveCount(0);
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    for (const theme of ['light', 'dark']) {
        test(`shared feedback design comparison ${viewport.width}x${viewport.height} ${theme}`, async ({ page }) => {
            await page.setViewportSize(viewport);
            await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
            await reactPortal(page);
            let health = heartbeat({ status: 'healthy', version: '1.7.0-test', spaces_count: 2, services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } });
            let releaseHealth;
            const healthGate = new Promise(resolve => { releaseHealth = resolve; });
            let firstCheck = true, blocked = false;
            await page.route(`${ORIGIN}/api/tool`, async route => {
                const tool = route.request().postDataJSON().tool;
                if (tool === 'system_whoami' && blocked) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'rate_limited', message: 'Synthetic access limit' }) });
                if (tool !== 'system_health') return route.fallback();
                if (firstCheck) { firstCheck = false; await healthGate; }
                return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(health) });
            });
            await page.goto(`${ORIGIN}/#/dashboard`);
            await expect.poll(() => page.evaluate(() => HivemindLegacyHost.session.identity().client_name)).toBe('qa-agent');
            await page.evaluate(() => { location.hash = '#/spaces'; });
            await expect(page.getByRole('button', { name: 'Create space', exact: true }).first()).toBeVisible();
            await page.evaluate(() => showToast('error', 'Synthetic persistent error'));
            await page.getByRole('button', { name: 'Create space', exact: true }).first().click();
            const createDialog = page.getByRole('dialog', { name: 'Create space' });
            await expect(createDialog).toBeVisible();
            await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
            await createDialog.getByRole('textbox', { name: 'Space ID' }).fill('synthetic');
            const createButton = createDialog.getByRole('button', { name: 'Continue', exact: true });
            await page.evaluate(() => showToast('warn', 'Synthetic dialog outcome'));
            await expect(page.locator('[data-slot="toast-title"]')).toBeVisible();
            // Hit-test the dialog action under the notice where the notice rests:
            // measured during its slide-in, it was still below the viewport.
            await atRest(page.locator('[data-slot="toast"]'));
            const continueReachable = async () => expect(await createButton.evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); })).toBe(true);
            if (viewport.width === 390) {
                await expectKnownDefect('#3071', 'the in-dialog notice rests over the Create space dialog footer and its Continue action at 390x844', continueReachable);
            } else {
                await continueReachable();
            }
            await compareDashboardDesignSystem(page, `1877-dialog-notice-${viewport.width}`, null, { ...SHELL_AUDIT, minimum: 20, screen: 'spaces' });
            if (process.env.HIVEMIND_QA1199_DS_DIR) await page.screenshot({ path: path.join(process.env.HIVEMIND_QA1199_DS_DIR, `1877-dialog-notice-${viewport.width}-${theme}.png`) });
            await page.keyboard.press('Escape');
            await page.locator('[data-slot="toast-close"]').click();
            await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
            await page.evaluate(() => { location.hash = '#/audit'; });
            await expect.poll(() => page.evaluate(() => AdminRouter.current().view)).toBe('audit');
            await page.evaluate(() => showToast('warn', 'Synthetic feedback'));
            await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Synthetic feedback');
            expect(await smallTouchTargets(page, '[data-slot="toast"] button')).toEqual([]);
            await compareDashboardDesignSystem(page, `1877-notice-${viewport.width}`, null, { ...SHELL_AUDIT, minimum: 20, screen: 'access' });
            if (process.env.HIVEMIND_QA1199_DS_DIR) {
                await page.screenshot({ path: path.join(process.env.HIVEMIND_QA1199_DS_DIR, `1877-notice-${viewport.width}-${theme}.png`) });
            }
            await page.locator('[data-slot="toast-close"]').click();
            await expect(page.locator('[data-slot="toast-title"]')).toHaveCount(0);
            // #804 retires the manual dialog; only the cached preview remains.
            await page.locator('#portalHealthDetails').hover();
            const preview = page.locator('[data-slot="preview-card-popup"]');
            await expect(preview).toContainText('Waiting for first check');
            await expect(page.locator('#portalCheckServices')).toHaveCount(0);
            releaseHealth();
            await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
            await page.keyboard.press('Escape');
            await page.evaluate(() => openConsolidationLauncher({ spaces: [], ctx: {
                identity: { client_name: 'qa-agent', permissions: ['read'] }, epoch: AdminRouter.epoch,
                sessionGeneration: currentSessionGeneration(),
            } }));
            const unavailable = page.getByRole('dialog', { name: 'Start a consolidation' });
            await expect(unavailable).toContainText('Write permission is required.');
            await compareDashboardDesignSystem(page, `1877-launcher-unavailable-${viewport.width}`, null, { ...SHELL_AUDIT, minimum: 20, screen: 'access' });
            if (process.env.HIVEMIND_QA1199_DS_DIR) {
                await page.screenshot({ path: path.join(process.env.HIVEMIND_QA1199_DS_DIR, `1877-launcher-unavailable-${viewport.width}-${theme}.png`) });
            }
            await page.keyboard.press('Escape');
            await expect(unavailable).toHaveCount(0);
            await page.evaluate(() => {
                const get = AdminViews.get;
                AdminViews.get = name => name === 'configuration' ? () => { throw new Error('synthetic'); } : get(name);
                location.hash = '#/operator/configuration';
            });
            await expect(page.locator('#content [data-slot="banner"]')).toContainText("Couldn't load this view");
            await compareDashboardDesignSystem(page, `1877-route-error-${viewport.width}`, null, { scope: '#content *', minimum: 0, screen: 'dashboard' });
            if (process.env.HIVEMIND_QA1199_DS_DIR) {
                await page.screenshot({ path: path.join(process.env.HIVEMIND_QA1199_DS_DIR, `1877-route-error-${viewport.width}-${theme}.png`) });
            }
            blocked = true;
            await page.reload();
            await expect(page.locator('#content [data-slot="banner"]')).toContainText('Synthetic access limit');
            await compareDashboardDesignSystem(page, `1877-access-blocked-${viewport.width}`, null, { scope: '#content *', minimum: 0, screen: 'dashboard' });
            if (process.env.HIVEMIND_QA1199_DS_DIR) {
                await page.screenshot({ path: path.join(process.env.HIVEMIND_QA1199_DS_DIR, `1877-access-blocked-${viewport.width}-${theme}.png`) });
            }
        });
    }
}

test('a hostile identity and version render as text', async ({ page }) => {
    const hostile = '<img src=x onerror="window.__portal634Xss=1">';
    await reactPortal(page);
    await page.route(`${ORIGIN}/api/tool`, async route => {
        const request = route.request().postDataJSON();
        if (request.tool !== 'system_whoami') return route.fallback();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ status: 'ok',
            client_name: hostile, auth_type: hostile, permissions: ['read', hostile], allowed_spaces: ['demo'] }) });
    });
    // #804: health is the fresh heartbeat shape; only the version is hostile.
    await page.route(`${ORIGIN}/health`, route => route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify(heartbeat({ status: 'healthy', version: hostile })) }));
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText(hostile);
    await expect(page.locator('#portalHealth')).toContainText('Storage · Inference healthy');
    await expect(page.locator('#headerVersion')).toHaveText('');
    expect(await page.locator('#identityBlock img, #portalTopbar img').count()).toBe(0);
    expect(await page.evaluate(() => window.__portal634Xss)).toBe(0);
});

test('theme applies to html so DS body portals follow it; the legacy island keeps its palette', async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'light' });
    await reactPortal(page);
    await signedIn(page);
    // Audit was the last route on the bare legacy island; since #1482 every
    // route has a DS surface. The bare island (no React owner) is measured
    // directly, and the Audit island now follows the DS theme.
    await page.evaluate(() => { location.hash = '#/audit'; });
    await expect.poll(() => routeViews(page)).toEqual(['audit']);
    const brand = page.locator('.hm-shell-brand');
    await expect(brand.locator('.hm-shell-wordmark')).toHaveCSS('font-family', /Newsreader/);
    await expect(brand.locator('.hm-shell-wordmark')).toHaveCSS('font-weight', '500');
    await expect(brand.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32.svg');
    await expect(page.locator('.hm-legacy-island')).toHaveAttribute('data-hm-island', 'access');
    await page.evaluate(() => {
        const bare = document.createElement('div');
        bare.className = 'hm-legacy-island';
        bare.id = 'bareLegacyIsland';
        document.querySelector('.hm-legacy-island').after(bare);
    });
    const background = selector => page.locator(selector).evaluate(node => getComputedStyle(node).backgroundColor);
    const bareBefore = await background('#bareLegacyIsland');
    const auditBefore = await background('.hm-legacy-island[data-hm-island]');
    await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe('dark');
    await expect(brand.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32-dark.svg');
    expect(await background('#bareLegacyIsland')).toBe(bareBefore);
    expect(await page.locator('#bareLegacyIsland').evaluate(node => getComputedStyle(node).isolation)).toBe('isolate');
    expect(await background('.hm-legacy-island[data-hm-island]')).not.toBe(auditBefore);
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
});

test('narrow drawer: keyboard open, navigation closes it and focus lands on the route', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await reactPortal(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    const trigger = page.getByRole('button', { name: 'Menu', exact: true });
    await trigger.focus();
    await page.keyboard.press('Enter');
    const drawer = page.getByRole('dialog', { name: 'Primary' });
    await expect(drawer).toBeVisible();
    expect(await drawer.evaluate(node => !document.getElementById('portalShellRoot').contains(node))).toBe(true);
    // The modal drawer hides the page from the accessibility tree meanwhile.
    await expect(page.locator('#sidebarMenuToggle button')).toHaveAttribute('aria-expanded', 'true');
    // Same named destinations as the wide sidebar, the brand link included,
    // each name unique and no live viewer link (#630 equivalents).
    const names = await drawer.locator('a').evaluateAll(links => links.map(link => link.getAttribute('aria-label') || link.textContent.trim()));
    expect(names).toEqual(['hivemind', 'Home', 'Spaces', 'Consolidation', 'Audit', 'Analytics', 'Configuration', 'Maintenance']);
    expect(await drawer.locator('a[href="/live"]').count()).toBe(0);
    // Escape closes the drawer and returns focus to the Menu button.
    await page.keyboard.press('Escape');
    await expect(drawer).toBeHidden();
    await expect(trigger).toBeFocused();
    await expect(trigger).toHaveAttribute('aria-expanded', 'false');
    await page.keyboard.press('Enter');
    await expect(drawer).toBeVisible();
    await drawer.locator('a[data-nav="spaces"]').click();
    await expect(drawer).toBeHidden();
    await expect.poll(() => routeViews(page)).toEqual(['spaces']);
    await expect(page.locator('#content')).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    // Tablet keeps the icon rail, like the old shell's 64px rail.
    await page.setViewportSize({ width: 768, height: 1024 });
    await expect.poll(() => page.locator('[data-slot="sidebar"]').evaluate(node => node.getBoundingClientRect().width)).toBeLessThan(100);
});

// #1197 Space frame: the React frame renders breadcrumb, name, counts, status
// and section tabs into the container Space Detail puts first in its body.
const SPACE_ROUTE = `${ORIGIN}/#/spaces/demo/memory/short`;
const frameTabs = page => page.getByRole('tablist', { name: 'Space sections' }).getByRole('tab');
const openSpace = async (page, url = SPACE_ROUTE) => {
    await page.goto(url);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
};

test('Space frame: one DS frame in the old frame place, over the hosted Space body', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    const state = await reactPortal(page);
    await openSpace(page);
    const frame = page.locator('#portalSpaceFrame');
    await expect(frame.getByRole('heading', { level: 1, name: 'Space demo', exact: true })).toHaveText('demo');
    await expect(frame.getByRole('heading', { level: 1 })).toHaveCSS('font-family', /Instrument Sans/);
    await expect(frame.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('link', { name: 'Spaces', exact: true }))
        .toHaveAttribute('href', '#/spaces');
    await expect(page.locator('#sdFrameCounts')).toHaveText('50 notes · 6 bank files');
    await expect(page.locator('#sdFrameStatus')).toContainText('Local only');
    await expect(frameTabs(page)).toHaveText(['Memory', 'Active work', 'Consolidation', 'Long memory', 'Rules', 'Access', 'Backups', 'Maintenance']);
    await expect(frame.getByRole('link', { name: 'Global audit', exact: true })).toHaveAttribute('href', '#/audit');
    expect(await page.evaluate(() => document.querySelector('#content .sd-page--hosted > #sdSpaceFrameHost > #portalSpaceFrame') !== null)).toBe(true);
    for (const old of ['.sd-frame__line', '.sd-space-nav', 'button.sd-space-tab', '.sd-breadcrumb']) await expect(page.locator(old)).toHaveCount(0);
    await expect(page.locator('h1')).toHaveCount(1);
    // #1197 recovery: the details disclosure (DS Collapsible, on the frame
    // line) and the fail-closed alert slot are the frame's own; no legacy markup.
    const details = frame.locator('[data-space-details]').getByRole('button', { name: 'Space details', exact: true });
    await expect(details).toHaveAttribute('aria-expanded', 'false');
    await details.click();
    await expect(frame.locator('#sdFrameDetails')).toBeVisible();
    await expect(frame.locator('#sdMeshReadiness')).toHaveCount(1);
    await expect(frame.locator('#sdFrameAlert')).toHaveCount(1);
    for (const old of ['#sdFrameDetailsSlot', '.sd-frame__details', '.sd-frame--hosted', '.sd-kv']) await expect(page.locator(old)).toHaveCount(0);
    const selected = frame.locator('[role="tab"][aria-selected="true"]');
    await expect(selected).toHaveText('Memory');
    await expect(page.locator('#sdSpacePanel')).toHaveAttribute('aria-labelledby', await selected.getAttribute('id'));
    expect(await page.evaluate(() => [...document.querySelectorAll('[id]')].map(node => node.id)
        .filter((id, index, all) => all.indexOf(id) !== index))).toEqual([]);
    // The frame has no read of its own.
    expect(state.calls.filter(call => call.tool === 'space_info')).toHaveLength(1);
    expect(state.errors).toEqual([]);
});

test('Space frame: tabs activate manually and the activated tab keeps focus and labels the panel', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    await reactPortal(page);
    await openSpace(page);
    const memory = page.getByRole('tab', { name: 'Memory', exact: true });
    await expect(memory).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#portalSpaceFrame [role="tab"][tabindex="0"]')).toHaveCount(1);
    await memory.focus();
    await page.keyboard.press('ArrowRight');
    const activity = page.getByRole('tab', { name: 'Active work', exact: true });
    await expect(activity).toBeFocused();
    await expect(page).toHaveURL(/#\/spaces\/demo\/memory\/short$/);
    await page.keyboard.press('Enter');
    await expect(page).toHaveURL(/#\/spaces\/demo\/activity$/);
    await expect(activity).toHaveAttribute('aria-selected', 'true');
    await expect(activity).toBeFocused();
    await expect(page.locator('#sdSpacePanel')).toHaveAttribute('aria-labelledby', await activity.getAttribute('id'));
    await page.keyboard.press('End');
    await page.keyboard.press(' ');
    await expect(page).toHaveURL(/#\/spaces\/demo\/maintenance$/);
    await expect(page.getByRole('tab', { name: 'Maintenance', exact: true })).toBeFocused();
});

test('Space frame: a read-only session lists Memory, Long memory and Rules without Global audit', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    await reactPortal(page, { options: { permissions: ['read'] } });
    await openSpace(page);
    await expect(frameTabs(page)).toHaveText(['Memory', 'Long memory', 'Rules']);
    await expect(page.locator('#portalSpaceFrame').getByRole('link', { name: 'Global audit' })).toHaveCount(0);
});

test('Space frame: leaving the space removes it and a late Space read never brings it back', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const state = await reactPortal(page);
    await signedIn(page);
    state.defer = { tool: 'space_info', promise: gate };
    await page.evaluate(() => { location.hash = '#/spaces/demo/memory/short'; });
    await expect(page.locator('#portalSpaceFrame').getByRole('heading', { level: 1 })).toHaveText('demo');
    await expect(frameTabs(page)).toHaveCount(0);
    await page.evaluate(() => { location.hash = '#/dashboard'; });
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    release();
    await expect.poll(() => state.calls.filter(call => call.tool === 'space_info').length).toBe(1);
    await page.waitForTimeout(300);
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    await expect(page.locator('#sdSpaceFrameHost')).toHaveCount(0);
});

test('Space frame: a Space that cannot be read keeps breadcrumb and name, without sections', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    await reactPortal(page, { options: { fail: { tool: 'space_info', message: 'Synthetic space unavailable' } } });
    await openSpace(page);
    const frame = page.locator('#portalSpaceFrame');
    await expect(frame.getByRole('heading', { level: 1, name: 'Space demo', exact: true })).toBeVisible();
    await expect(frame.getByRole('link', { name: 'Spaces', exact: true })).toBeVisible();
    await expect(frameTabs(page)).toHaveCount(0);
    await expect(page.locator('h1')).toHaveCount(1);
    await expect(page.locator('#content')).toContainText('Synthetic space unavailable');
});

test('Space frame: a metadata refresh updates the React counts and never writes into them', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    const state = await reactPortal(page);
    await openSpace(page);
    await expect(page.locator('#sdFrameCounts')).toHaveText('50 notes · 6 bank files');
    state.spaces[0].live_notes_count = 51;
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#sdFrameCounts')).toHaveText('51 notes · 6 bank files');
    await expect(page.locator('#sdFrameCounts .mono-data')).toHaveCount(0);
    // The status stays the React Lozenge; the old frame's marker never replaces it.
    await expect(page.locator('#sdFrameStatus [data-slot="lozenge"]')).toHaveText('Local only');
    await expect(page.locator('#sdFrameStatus .status-dot-wrap')).toHaveCount(0);
    await expect(page.locator('#portalSpaceFrame').getByRole('heading', { level: 1 })).toHaveText('demo');
});

// #1197 recovery: the Spaces list, the Space frame, Memory and Active work are
// complete DS screens. They follow the shell theme (no forced-light island),
// draw no legacy markup class outside the retained legacy fragments, and keep
// 44px pointer regions around the catalogue paint.
const LEGACY_MARKUP = ['.page-header', '.panel', '.status-dot', '.pill', '.chip', '.btn', '.sd-note', '.sd-facet',
    '.sd-activity-row', '.sd-memory', '.sd-frame', '.spaces-activity-link', '.mono-data', '.state', '.server-msg'];
for (const [name, hash, ready] of [
    ['Spaces list', '#/spaces', '#spacesPage tbody tr'],
    ['Memory', '#/spaces/demo/memory/short', '#sdMemoryGrid #sdShortBody'],
    ['Active work', '#/spaces/demo/activity', '#sdActivityList > li'],
]) {
    test(`${name}: DS screen follows the shell theme without legacy markup`, async ({ page }) => {
        // This file always serves the React entry, whatever HM_PORTAL_ENTRY says.
        test.skip(name !== 'Spaces list', "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
        await page.emulateMedia({ colorScheme: 'light' });
        const state = await reactPortal(page);
        await signedIn(page);
        await page.evaluate(target => { location.hash = target; }, hash);
        await expect(page.locator(ready).first()).toBeVisible();
        await expect(page.locator('html')).toHaveAttribute('data-hm-screen', hash === '#/spaces' ? 'spaces' : 'space');
        const paint = () => page.locator('#content').evaluate(node => {
            const island = getComputedStyle(node.parentElement), frame = document.querySelector('#portalSpaceFrame, #spacesPage');
            return [island.backgroundColor, getComputedStyle(frame).color];
        });
        const light = await paint();
        await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', 'dark');
        const dark = await paint();
        expect(dark[0], 'the island surface follows the theme').not.toBe(light[0]);
        expect(dark[1], 'the screen text follows the theme').not.toBe(light[1]);
        expect(await page.locator('#portalSpaceFrame[data-hm-theme], #spacesPage [data-hm-theme], .hm-memory[data-hm-theme], .hm-activity[data-hm-theme]').count()).toBe(0);
        const leaks = await page.locator('#content').evaluate((node, selectors) => selectors
            .flatMap(selector => [...node.querySelectorAll(selector)].filter(el => !el.closest('.hm-legacy-fragment')).map(() => selector)), LEGACY_MARKUP);
        expect(leaks, 'no legacy markup in the migrated regions').toEqual([]);
        expect(await smallTouchTargets(page, '#content :is(button, a[href], [role="tab"]):not(.hm-legacy-fragment *, #sdShortFilters *)')).toEqual([]);
        // The bounded filter row scrolls: check its controls where they are shown.
        if (await page.locator('#sdShortFilters').isVisible()) {
            for (const [edge, selector] of [['top', '#sdShortFacets button'], ['bottom', '#sdShortFilters .hm-filter-grid button']]) {
                await page.locator('#sdShortFilters').evaluate((node, end) => { node.scrollTop = end === 'top' ? 0 : node.scrollHeight; }, edge);
                expect(await smallTouchTargets(page, selector), `filters ${edge}`).toEqual([]);
            }
        }
        expect(state.errors).toEqual([]);
    });
}

// #1203 documents panel: the React shell draws the filters, the catalogue, its
// states, the pager and the detail Drawer from the state Space Detail publishes
// into its mount; reads, cursors and actions stay with Space Detail.
const DOCUMENTS_ROUTE = `${ORIGIN}/#/spaces/demo/documents`;
const HOSTILE = '<img src=x onerror="window.__docs_xss=1">';

test('Documents: the DS panel replaces the legacy panel and renders server text as text', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    const state = await reactPortal(page);
    state.documents = [
        { document_id: 'doc-1', filename: `${HOSTILE}.md`, source_path: `/captures/${HOSTILE}/${'long/'.repeat(20)}file.md`, origin: 'document',
          sha256: 'a'.repeat(64), ingestion_status: 'succeeded', size_bytes: 2048, chunk_count: 3, ingested_at: '2026-09-30T10:00:00Z' },
        { document_id: 'doc-2', filename: 'archive.md', source_path: '/archive/archive.md', origin: 'surprise', ingestion_status: 'future_status' },
    ];
    await openSpace(page, DOCUMENTS_ROUTE);
    const list = page.locator('#sdDocumentsList');
    const table = list.getByRole('table', { name: 'Document catalog — source and version metadata' });
    await expect(table.getByRole('row')).toHaveCount(3);
    await expect(table).toHaveAttribute('data-slot', 'table');
    await expect(list.locator('table.data-table')).toHaveCount(0);
    await expect(table.getByRole('row').nth(1)).toContainText(HOSTILE);
    await expect(table.getByRole('row').nth(1)).toContainText('Document');
    await expect(table.getByRole('row').nth(2)).toContainText('Unknown origin');
    await expect(table.getByRole('row').nth(2)).toContainText('surprise');
    await expect(table.getByRole('row').nth(2)).toContainText('future_status');
    await expect(list.locator('img')).toHaveCount(0);
    expect(await page.evaluate(() => window.__docs_xss)).toBeUndefined();
    expect(await page.evaluate(() => document.querySelectorAll('#sdDocumentsReactHost [data-hm-documents="react"]').length)).toBe(1);
    // The filters are design system controls: no native select or legacy button remains.
    await expect(page.locator('[data-documents-filter]')).toHaveCount(3);
    await expect(page.locator('#sdDocumentsReactHost select')).toHaveCount(0);
    await expect(page.locator('#sdDocumentsReactHost .btn')).toHaveCount(0);
    await expect(page.locator('#sdDocumentsReactHost .status-dot')).toHaveCount(0);
    expect(await page.evaluate(() => [...document.querySelectorAll('[id]')].map(node => node.id)
        .filter((id, index, all) => all.indexOf(id) !== index))).toEqual([]);
    expect(state.unexpected).toEqual([]);
});

test('Documents: inspect from the React row loads the detail once and keeps focus on close', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    const state = await reactPortal(page);
    await openSpace(page, DOCUMENTS_ROUTE);
    const list = page.locator('#sdDocumentsList');
    const first = list.getByRole('button', { name: /^Inspect / }).first();
    await expect(first).toBeVisible();
    const reads = () => state.calls.filter(call => call.tool === 'long_document_get').length;
    await first.focus();
    await page.keyboard.press('Enter');
    const detail = page.locator('#sdDocumentDetail');
    await expect(page.getByRole('dialog', { name: 'Document details' })).toBeVisible();
    await expect(detail.locator('h4')).toBeVisible();
    await expect(detail.locator('.sd-meta-row').first()).toBeVisible();
    await expect(list.locator('tr[data-selected]')).toHaveCount(1);
    await expect.poll(reads).toBe(1);
    // Content is fetched only on request, and by the legacy action hook.
    expect(state.calls.filter(call => call.tool === 'long_document_get' && call.arguments.include_content)).toHaveLength(0);
    await page.getByRole('button', { name: 'Close document inspector' }).click();
    await expect(list.locator('tr[data-selected]')).toHaveCount(0);
    await expect(first).toBeFocused();
    expect(reads()).toBe(1);
    expect(state.unexpected).toEqual([]);
});

// Review R1-F1: the Space island follows the shell theme on this route, so the retained
// legacy controls must stay readable in their hover state in both themes.
for (const theme of ['light', 'dark']) test(`Documents: the retained legacy controls keep their contrast on hover (${theme})`, async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    await page.addInitScript(value => { try { localStorage.setItem('hivemind.portal.theme', value); } catch (_) { /* default theme */ } }, theme);
    await reactPortal(page);
    await openSpace(page, DOCUMENTS_ROUTE);
    for (const control of [page.locator('#sdLongBody').locator('xpath=ancestor::div[contains(@class,"tier-long")]').locator('[data-action="sd-long-refresh"]'), page.locator('#sdLongTab-overview')]) {
        await control.hover();
        await page.waitForTimeout(400);
        const ratio = await control.evaluate(element => {
            const channels = value => (value.match(/[\d.]+/g) || []).map(Number);
            const luminance = ([r, g, b]) => [r, g, b].map(c => { const v = c / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
                .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
            // The fill the user sees: translucent backgrounds composite over their ancestors.
            let [r, g, b] = [255, 255, 255];
            const layers = [];
            for (let node = element; node; node = node.parentElement) layers.unshift(channels(getComputedStyle(node).backgroundColor));
            for (const [lr, lg, lb, la = 1] of layers) { r = lr * la + r * (1 - la); g = lg * la + g * (1 - la); b = lb * la + b * (1 - la); }
            const [hi, lo] = [luminance(channels(getComputedStyle(element).color)), luminance([r, g, b])].sort((x, y) => y - x);
            return (hi + 0.05) / (lo + 0.05);
        });
        expect(ratio).toBeGreaterThanOrEqual(4.5);
    }
});

test('Documents: leaving the Space leaves no React draw behind', async ({ page }) => {
        test.skip(true, "Retired React Space presentation; replaced by accepted BASE1510/LONG1517 child suites and admin_space_switch_1520");
    await reactPortal(page);
    await openSpace(page, DOCUMENTS_ROUTE);
    await expect(page.locator('#sdDocumentsList').getByRole('table')).toBeVisible();
    await page.evaluate(() => { location.hash = '#/dashboard'; });
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    await expect(page.locator('#sdDocumentsReactHost')).toHaveCount(0);
    await expect(page.locator('#sdDocumentsList')).toHaveCount(0);
    await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('the skip link focuses the route content and never changes the route', async ({ page }) => {
    await reactPortal(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/consolidation`);
    await expect(page.locator('#identityBlock .identity-name')).toHaveText('qa-agent');
    await expect.poll(() => routeViews(page)).toEqual(['space-detail']);
    // Route-local state that a re-dispatch or a hashchange cleanup would dispose.
    await page.evaluate(() => {
        window.__hashChanges = 0;
        window.addEventListener('hashchange', () => { window.__hashChanges += 1; });
        document.querySelector('#content > *').dataset.skipMarker = 'kept';
    });
    const mounts = await page.evaluate(() => HivemindLegacyHost.activeMounts().length);
    const skip = page.locator('a[data-slot="skip-link"]');
    await skip.focus();
    await expect(skip).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(page.locator('#content')).toBeFocused();
    await expect(page).toHaveURL(/#\/spaces\/demo\/consolidation$/);
    expect(await page.evaluate(() => window.__hashChanges)).toBe(0);
    expect(await page.locator('#content > [data-skip-marker="kept"]').count()).toBe(1);
    expect(await page.evaluate(() => HivemindLegacyHost.activeMounts().length)).toBe(mounts);
    expect(await routeViews(page)).toEqual(['space-detail']);
});

test('a settled sidebar width change reaches legacy views as one window resize', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await reactPortal(page);
    await signedIn(page);
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    const islandWidth = () => page.locator('.hm-legacy-island').evaluate(node => Math.round(node.getBoundingClientRect().width));
    const wide = await islandWidth();
    await page.evaluate(() => {
        window.__resizes = 0;
        window.addEventListener('resize', () => { window.__resizes += 1; });
    });
    // Toggling the rail resizes the content column without resizing the window.
    await page.locator('#sidebarMenuToggle button').click();
    await expect.poll(() => page.evaluate(() => window.__resizes)).toBe(1);
    expect(await islandWidth()).toBeGreaterThan(wide);
    await page.waitForTimeout(300);
    expect(await page.evaluate(() => window.__resizes)).toBe(1);
});

// #2288: the icon rail shows the hivemind mark in place of the folded header
// (DS 0.30.0 Sidebar railHeader); one brand link is exposed at a time.
test('the icon rail shows the hivemind mark, a named 44px link home, in place of the header', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await reactPortal(page);
    await signedIn(page);
    const brandLinks = page.getByRole('link', { name: 'hivemind', exact: true });
    const header = page.locator('a.hm-shell-brand');
    const mark = page.locator('[data-slot="sidebar-rail-header"] a.hm-shell-rail-brand');
    await expect(header).toBeVisible();
    await expect(mark).toBeHidden();
    await expect(brandLinks).toHaveCount(1);
    await page.locator('#sidebarMenuToggle button').click();
    await expect.poll(() => page.locator('[data-slot="sidebar"]').evaluate(node => node.getBoundingClientRect().width)).toBeLessThan(100);
    await expect(mark).toBeVisible();
    await expect(header).toBeHidden();
    await expect(brandLinks).toHaveCount(1);
    await expect(mark).toHaveAttribute('href', '#/dashboard');
    await expect(mark.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32.svg');
    // Centered on the icon column, in the DS 32px control square. The width
    // poll above passes mid-collapse (width .32s after 80ms, item translate):
    // measure the centring once the rail has settled, same 1px bound.
    const offset = async () => {
        const box = await mark.boundingBox();
        const item = await page.locator('#sidebarNav a[data-nav]').first().boundingBox();
        return Math.abs((box.x + box.width / 2) - (item.x + item.width / 2));
    };
    await expect.poll(offset).toBeLessThan(1);
    const box = await mark.boundingBox();
    expect(Math.round(box.width)).toBe(32);
    expect(Math.round(box.height)).toBe(32);
    expect(await smallTouchTargets(page, '[data-slot="sidebar-rail-header"] a')).toEqual([]);
    // smallTouchTargets skips its hit probe this close to the edge: probe the 44px region directly.
    expect(await mark.evaluate(link => {
        const r = link.getBoundingClientRect(), cx = r.x + r.width / 2, cy = r.y + r.height / 2;
        return [[cx, cy - 21], [cx, cy + 21], [cx - 21, cy], [cx + 21, cy]].map(([x, y]) => link.contains(document.elementFromPoint(x, y)));
    })).toEqual([true, true, true, true]);
    await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
    await expect(mark.locator('img')).toHaveAttribute('src', '/static/img/hivemind-mark-32-dark.svg');
    await mark.click();
    await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
    await page.locator('#sidebarMenuToggle button').click();
    await expect(header).toBeVisible();
    await expect(mark).toBeHidden();
    await expect(brandLinks).toHaveCount(1);
});

// Recovery (#1196, accepted Dashboard #1199): the chrome has one presentation
// on every route and on the login surface: catalogue paint, DS header controls
// and transparent 44px pointer regions around them.
const CHROME_TARGETS = '#portalTopbar :is(button,label), [data-slot="sidebar"] :is(a,button), [data-slot="drawer-popup"] :is(a,button)';
const LOGIN_TARGETS = '#loginOverlay :is(button,a,[data-slot="input-control"])';
// Off the Dashboard (and while the login is shown) the document has no screen marker.
const SHELL_OFF_DASHBOARD = { ...SHELL_AUDIT, screen: '' };

async function chromeTargets(page, width) {
    let findings;
    if (width < 768) {
        await page.getByRole('button', { name: 'Menu', exact: true }).click();
        await expect(page.getByRole('dialog', { name: 'Primary' })).toBeVisible();
        // smallTouchTargets skips its hit probes near the viewport edge, so a
        // drawer still sliding in from the left was never probed: measure it at rest.
        await atRest(page.locator('[data-slot="drawer-popup"]'));
        findings = await smallTouchTargets(page, CHROME_TARGETS);
        // At rest the drawer's 32px navigation links sit on a 38px pitch, so each
        // 44px region overlaps the next link's and the probe lands on that link.
        const navLinks = new Set(await page.locator('[data-slot="drawer-popup"] a.hm-shell-nav-target').evaluateAll(links => links.map(link => link.getAttribute('aria-label') || link.id || link.textContent.trim().slice(0, 60))));
        // Only a navigation link whose probe lands on another navigation link
        // (names as smallTouchTargets prints them); any other finding stays strict.
        const navOverlap = finding => {
            const [name, hit] = finding.split(': 44px pointer region intercepted by ');
            return navLinks.has(name) && !!hit?.startsWith('A.hm-shell-nav-target ');
        };
        await expectKnownDefect('#3072', 'adjacent drawer navigation links overlap their 44px pointer regions at 390x844',
            async () => expect(findings.filter(navOverlap)).toEqual([]));
        findings = findings.filter(finding => !navOverlap(finding));
    } else {
        findings = await smallTouchTargets(page, CHROME_TARGETS);
    }
    expect(findings).toEqual([]);
    if (width < 768) await page.keyboard.press('Escape');
    // The Dashboard's DS header controls, never native lookalikes.
    await expect(page.locator('#portalTopbar :is(select, input[type="checkbox"]):not([aria-hidden="true"])')).toHaveCount(0);
    const auto = page.getByRole('checkbox', { name: 'Auto-refresh', exact: true });
    const label = page.locator('#portalAutoControl label');
    await label.scrollIntoViewIfNeeded();
    const box = await label.boundingBox();
    // Exercise the transparent part of the 44px target, beyond the label's paint.
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2 + 20);
    await expect(auto).toHaveAttribute('aria-checked', 'true');
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2 + 20);
    await expect(auto).toHaveAttribute('aria-checked', 'false');
}

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
    test(`44px chrome targets and route fallback at ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await reactPortal(page);
        await page.goto(`${ORIGIN}/#/not-a-route`);
        await expect(page).toHaveURL(/#\/dashboard$/);
        await expect.poll(() => routeViews(page)).toEqual(['dashboard']);
        await chromeTargets(page, width);
        // An auto-refresh eligible legacy route keeps the same chrome.
        await page.evaluate(() => { location.hash = '#/spaces/demo/memory/short'; });
        await expect.poll(() => routeViews(page)).toEqual(['space-detail']);
        await expect(page.locator('#portalAutoControl')).toBeVisible();
        await chromeTargets(page, width);
        // Chrome hit regions never reach into the legacy island. The migrated
        // Space regions (#1197 recovery) carry their own DS regions; legacy
        // fragments inside them still have none.
        expect(await page.locator('.hm-legacy-island button').evaluateAll(buttons => buttons
            .filter(button => !button.closest('#spacesPage, #portalSpaceFrame, .hm-memory, .hm-activity, [data-space-base]') || button.closest('.hm-legacy-fragment'))
            .filter(button => getComputedStyle(button, '::after').content === '""' && getComputedStyle(button, '::after').minHeight === '44px')
            .map(button => button.textContent.trim()))).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });

    test(`login keeps catalogue paint with 44px regions at ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await reactPortal(page, { session: false });
        await signInMethods(page);
        await page.goto(`${ORIGIN}/#/spaces`);
        // #3123: the card's DS input is now the local sign-in email (no token field).
        const token = page.locator('#loginOverlay').getByRole('textbox', { name: 'Email', exact: true });
        await expect(token).toBeVisible();
        await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
        await expect(page.locator('#loginOverlay')).not.toContainText(TOKEN_SIGN_IN_TEXT);
        expect(await smallTouchTargets(page, LOGIN_TARGETS)).toEqual([]);
        await expect(page.locator('#loginOverlay a[href="/live"]')).toHaveCount(0);
        // Login type is the DS body text whatever route it covers.
        await expect(page.locator('.hm-shell-login-panel')).toHaveCSS('font-size', '16px');
        await expect(page.locator('.hm-shell-login-panel')).toHaveCSS('font-family', /Instrument Sans/);
        // The transparent band around the painted input focuses it.
        const box = await page.locator('#loginOverlay [data-slot="input-control"]:has(input[name="email"])').boundingBox();
        const band = (44 - box.height) / 2;
        expect(band).toBeGreaterThan(0);
        for (const y of [box.y - band / 2, box.y + box.height + band / 2]) {
            await token.blur();
            await expect(token).not.toBeFocused();
            await page.mouse.click(box.x + box.width / 2, y);
            await expect(token).toBeFocused();
        }
    });
}

test('shell chrome and login match the catalogue off the Dashboard in both themes', async ({ page: login, browser }) => {
    await login.setViewportSize({ width: 1440, height: 900 });
    await reactPortal(login, { session: false });
    await signInMethods(login);
    await login.goto(`${ORIGIN}/#/spaces`);
    await expect(login.locator('#loginOverlay').getByRole('textbox', { name: 'Email', exact: true })).toBeVisible();
    await expect(login.locator('#loginToken')).toHaveCount(0);
    for (const theme of ['light', 'dark']) {
        await login.evaluate(value => { document.documentElement.dataset.hmTheme = value; }, theme);
        await compareDashboardDesignSystem(login, 'shell-login', null, SHELL_OFF_DASHBOARD);
    }
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const state = await reactPortal(page);
    await page.goto(`${ORIGIN}/#/spaces/demo/memory/short`);
    await expect.poll(() => routeViews(page)).toEqual(['space-detail']);
    await expect(page.locator('#portalAutoControl')).toBeVisible();
    for (const theme of ['light', 'dark']) {
        if (await page.locator('html').getAttribute('data-hm-theme') !== theme) await page.getByRole('button', { name: 'Dark theme', exact: true }).click();
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        await compareDashboardDesignSystem(page, 'shell-space', null, SHELL_OFF_DASHBOARD);
        await compareDashboardDesignSystem(page, 'shell-secondary-hover', { kind: 'hover', target: '#portalRefresh' }, SHELL_OFF_DASHBOARD);
        await compareDashboardDesignSystem(page, 'shell-nav-focus', { kind: 'focus', target: 'a[data-nav="audit"]' }, SHELL_OFF_DASHBOARD);
        await page.getByRole('combobox', { name: 'Refresh interval', exact: true }).click();
        await expect(page.getByRole('listbox')).toBeVisible();
        await compareDashboardDesignSystem(page, 'shell-interval-open', null, SHELL_OFF_DASHBOARD);
        await page.keyboard.press('Escape');
        await expect(page.getByRole('listbox')).toHaveCount(0);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('button', { name: 'Menu', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Primary' })).toBeVisible();
    await compareDashboardDesignSystem(page, 'shell-drawer', null, SHELL_OFF_DASHBOARD);
    expect(state.errors).toEqual([]);
    await page.close();
});
