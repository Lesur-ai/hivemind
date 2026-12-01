/**
 * P10-4 (#192) Mesh view — REAL-SHELL integration proof (P8-7 gate pattern).
 *
 * The node:vm harness (tests/js/admin_mesh_runtime.mjs) proves views-mesh.js's
 * logic fast and mutation-proof against a stubbed shell, calling the registered
 * view functions directly. It cannot prove behaviours the REAL shell owns: hash
 * routing through admin-app.js's `_matchRoute`/`AdminRouter._dispatch`, the
 * capability-gated sidebar nav item appearing/disappearing based on a REAL
 * `GET /api/admin/mesh/availability`, and the real `showDestructiveModal`'s
 * disabled-until-typed-match confirm button. This spec drives the REAL bundle
 * (admin.html + admin-api.js + admin-app.js + every view module, unmodified) in
 * headless chromium.
 */

import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, PORTAL_BOOTSTRAP, REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(HERE, '../../src/live_mem/static');
const ORIGIN = 'http://admin-mesh.e2e';

const CONTENT_TYPE = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
};

function json(route, obj, status = 200) {
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(obj) });
}

function serveStatic(route, relPath) {
    const file = path.join(STATIC, relPath);
    if (!file.startsWith(STATIC) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        return route.fulfill({ status: 404, body: 'not found' });
    }
    return route.fulfill({
        status: 200,
        contentType: CONTENT_TYPE[path.extname(file)] || 'application/octet-stream',
        body: fs.readFileSync(file),
    });
}

function deferred() {
    let resolve;
    const promise = new Promise(res => { resolve = res; });
    return { promise, resolve };
}

const FINGERPRINT = 'hm1:' + 'a'.repeat(64);
const READY_TOKEN = 'a'.repeat(64);

const joinCheckbox = (page, id) => REACT_ENTRY
    ? page.locator(`[data-mesh-control="${id}"]`).getByRole('checkbox')
    : page.locator(`#${id}`);

// #1875: Mesh dialogs are DS dialogs named by their title; the space drawer
// is a DS drawer named by its space id.
const meshDialog = (page, name) => page.getByRole('dialog', { name, exact: true });
const typedConfirmation = dialog => dialog.getByRole('textbox', { name: /to confirm$/ });
async function chooseSource(page, spaceId) {
    await meshDialog(page, 'Create invitation').getByRole('combobox', { name: 'Ready source space' }).click();
    await page.getByRole('option', { name: spaceId, exact: true }).click();
}

function readySource(spaceId = 'demo') {
    return {
        space_id: spaceId, state: 'ready', source_ready: true,
        source_initializable: false, can_create_invitation: true, resumable: false,
        reason_code: 'ready', message: 'Ready to create an invitation.',
        state_token: READY_TOKEN,
    };
}

function initializableSource(spaceId = 'demo') {
    return {
        space_id: spaceId, state: 'local_only_can_prepare', source_ready: false,
        source_initializable: true, can_create_invitation: false, resumable: false,
        reason_code: 'local_only_can_prepare', message: 'This local space can be prepared.',
        state_token: 'b'.repeat(64),
    };
}

function resumableSource(spaceId = 'resume-me') {
    return {
        space_id: spaceId, state: 'preparing', source_ready: false,
        source_initializable: true, can_create_invitation: false, resumable: true,
        reason_code: 'preparing', message: 'Preparation can resume.',
        state_token: 'c'.repeat(64),
    };
}

const JOIN_PAIR = 'pair_' + 'c'.repeat(32);
const JOIN_SPACE = 'meshspace';
const JOIN_CODE = Buffer.from(JSON.stringify({
    v: 1, secret: 'one-time-secret', source_endpoint: 'https://source.e2e', invitation: 'SIGNED_INVITATION_B64',
})).toString('base64url');

function joinPreview(reason = 'create_blank_space') {
    return {
        status: 'ok',
        preview: {
            pair_id: JOIN_PAIR, space_id: JOIN_SPACE, source_fingerprint: 'hm1:' + 'b'.repeat(64),
            source_endpoint: 'https://source.e2e', membership_epoch: 1,
            issued_at_ms: 1_800_000_000_000, expires_at_ms: 1_800_003_600_000,
        },
        target: {
            space_id: JOIN_SPACE, exists: reason !== 'create_blank_space', blank: reason !== 'populated_target',
            reserved: false, pairing_state: null, reason_code: reason,
            can_accept_existing: reason === 'use_existing_blank_space',
            can_create_and_accept: reason === 'create_blank_space',
            can_retry_accept: false, requested_scopes: null,
        },
    };
}

function statusBody(pairings = [], healthy = true, sourceReadiness = [readySource()], overrides = {}) {
    return {
        status: 'ok', enabled: true, healthy,
        display_name: 'e2e-instance', public_url: 'https://source.e2e', fingerprint: FINGERPRINT,
        pairings, source_readiness: sourceReadiness,
        eligible_spaces: sourceReadiness
            .filter(entry => entry.can_create_invitation === true)
            .map(entry => entry.space_id),
        ...overrides,
    };
}

// Wires the standard boot sequence (health/whoami/spaces) plus a controllable
// Mesh admin surface. `meshEnabled: false` makes /api/admin/mesh/availability 404,
// exactly like the real middleware when HIVEMIND_MESH_ENABLED=false (it is
// never mounted at all — see mesh_admin.py / server.py).
async function routeShell(page, {
    permissions, meshEnabled, pairings = [], members = null, meshHealthy = true,
    invitationSecret = 'E2E-SECRET-VALUE', sourceReadiness = [readySource()],
    prepareResponse = { status: 'ok', result: 'prepared', source: readySource() },
    invitationResponse = null,
    acceptResponse = { status: 'ok', pair_id: 'pair_e2e', state: 'claimed' },
    spaceListResponse = { status: 'ok', spaces: [{ space_id: 'demo' }] },
    pairingsTruncated = false,
    previewResponse = joinPreview(),
    approvalResponse = { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed', approval: 'pending' },
    enrollResponse = { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 },
    spaceCreateResponse = { status: 'created', space_id: JOIN_SPACE },
}) {
    const state = { tools: [], meshCalls: [] };
    await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        const p = url.pathname;

        if (p === '/health') return json(route, { version: 'e2e' });
        if (p === '/api/spaces') return json(route, { status: 'ok', spaces: [] });

        if (p === '/api/tool') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.tools.push(body.tool);
            if (body.tool === 'system_whoami') {
                return json(route, {
                    status: 'ok', client_name: 'admin-e2e', auth_type: 'stored',
                    token_hash: 'e2e-hash', permissions,
                });
            }
            if (body.tool === 'space_create') {
                state.meshCalls.push({ action: 'space_create', body: body.args || body.arguments || body });
                return json(route, spaceCreateResponse);
            }
            if (body.tool === 'space_list') {
                const response = typeof spaceListResponse === 'function'
                    ? await spaceListResponse()
                    : spaceListResponse;
                return json(route, response);
            }
            return json(route, { status: 'error', message: 'unexpected tool ' + body.tool });
        }

        if (p === '/api/admin/mesh/availability') {
            state.meshCalls.push('availability');
            if (!meshEnabled) return route.fulfill({ status: 404, body: 'not found' });
            return json(route, { status: 'ok' });
        }
        if (p === '/api/admin/mesh/status') {
            state.meshCalls.push('status');
            if (!meshEnabled) return route.fulfill({ status: 404, body: 'not found' });
            const healthy = typeof meshHealthy === 'function' ? meshHealthy() : meshHealthy;
            const readiness = typeof sourceReadiness === 'function' ? sourceReadiness() : sourceReadiness;
            return json(route, statusBody(pairings, healthy, readiness, {
                pairings_truncated: pairingsTruncated,
            }));
        }
        if (p === '/api/admin/mesh/prepare-source') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.meshCalls.push({ action: 'prepare-source', body });
            const response = typeof prepareResponse === 'function' ? await prepareResponse(body) : prepareResponse;
            return json(route, response, response && response.code === 'source_state_changed' ? 409 : 200);
        }
        if (p === '/api/admin/mesh/invitation') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.meshCalls.push({ action: 'invitation', body });
            const response = typeof invitationResponse === 'function'
                ? await invitationResponse(body)
                : invitationResponse;
            return json(route, response || {
                status: 'ok', pair_id: 'pair_e2e', secret: invitationSecret,
                invitation: 'SIGNED_INVITATION_B64', source_endpoint: 'https://source.e2e',
                source_fingerprint: FINGERPRINT,
            });
        }
        if (p === '/api/admin/mesh/accept') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.meshCalls.push({ action: 'accept', body });
            const response = typeof acceptResponse === 'function'
                ? await acceptResponse(body)
                : acceptResponse;
            return json(route, response);
        }
        if (p === '/api/admin/mesh/invitation-preview') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.meshCalls.push({ action: 'invitation-preview', body });
            return json(route, typeof previewResponse === 'function' ? await previewResponse(body) : previewResponse);
        }
        if (p.startsWith('/api/admin/mesh/approval/')) {
            state.meshCalls.push({ action: 'approval', pairId: decodeURIComponent(p.slice('/api/admin/mesh/approval/'.length)) });
            return json(route, typeof approvalResponse === 'function' ? await approvalResponse() : approvalResponse);
        }
        if (p === '/api/admin/mesh/enroll') {
            const body = JSON.parse(route.request().postData() || '{}');
            state.meshCalls.push({ action: 'enroll', body });
            return json(route, typeof enrollResponse === 'function' ? await enrollResponse(body) : enrollResponse);
        }
        if (p === '/api/admin/mesh/evict') {
            state.meshCalls.push('evict');
            return json(route, { status: 'ok', pair_id: 'pair_evict', state: 'cancelled', evicted_node: 'node0' });
        }
        if (p.startsWith('/api/admin/mesh/members/')) {
            const spaceId = decodeURIComponent(p.slice('/api/admin/mesh/members/'.length));
            state.meshCalls.push({ action: 'members', spaceId });
            return json(route, members || { status: 'ok', space_id: spaceId, membership_epoch: 1, members: [] });
        }

        if (p === '/' || p === '/') return serveStatic(route, PORTAL_ENTRY);
        if (p.startsWith('/static/')) return serveStatic(route, p.slice('/static/'.length));
        return route.fulfill({ status: 404, body: '' });
    });
    return state;
}

test('real shell: a direct #/mesh deep link when Mesh is unavailable renders no failing controls and fires no mesh POST', async ({ page }) => {
    const s = await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: false });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.getByText('Mesh is not available')).toBeVisible();
    await expect(page.locator('[data-action="mesh-create-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-action="mesh-accept-invitation"]')).toHaveCount(0);
    expect(s.meshCalls.filter(c => typeof c === 'object')).toEqual([]);
});

test('real shell: a direct #/mesh/<space-id> deep link when Mesh is unavailable renders no failing controls', async ({ page }) => {
    const s = await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: false });
    await page.goto(`${ORIGIN}/#/mesh/demo`);
    await expect(page.getByText('Mesh is not available')).toBeVisible();
    await expect(page.locator('[data-action="mesh-create-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-action="mesh-accept-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-mesh-action]')).toHaveCount(0);
    expect(s.meshCalls.filter(c => typeof c === 'object')).toEqual([]);
});

test('real shell: an unhealthy-but-reachable Mesh status (200, healthy:false) renders no failing controls on either route', async ({ page }) => {
    // mesh_admin.py's process-lock check is unconditional and precedes even
    // GET /status, so healthy:false can only appear in a genuinely successful
    // response via a narrow lock-loss race — it must be treated exactly like
    // an unreachable Mesh, not like a live, actionable instance.
    await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true, meshHealthy: false,
        pairings: [{ pair_id: 'pair_issued', role: 'source', state: 'issued', space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'] }],
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.getByText('Project Mesh')).toBeVisible();
    await expect(page.locator('[data-action="mesh-create-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-action="mesh-accept-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-mesh-action]')).toHaveCount(0);

    await page.goto(`${ORIGIN}/#/mesh/demo`);
    await expect(page.getByText('Mesh is not available')).toBeVisible();
    await expect(page.locator('[data-action="mesh-create-invitation"]')).toHaveCount(0);
    await expect(page.locator('[data-mesh-action]')).toHaveCount(0);
});

test('real shell: a Create Invitation dialog never outlives a route change to fire the POST after a health flip', async ({ page }) => {
    // The Create dialog holds no navigation lock, so Back/Forward still
    // dispatches a real route change and a fresh loadStatus(). The route
    // change disposes the workspace mount and closes the dialog: its confirm
    // can no longer fire against a status read for a route that no longer
    // exists. The controller's click-time availability re-check stays as
    // defense in depth (tests/js/admin_mesh_runtime.mjs). Mesh's health
    // changed meanwhile, so Create is not offered again.
    let healthy = true;
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true, meshHealthy: () => healthy,
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Create invitation' }).click();
    const dialog = meshDialog(page, 'Create invitation');
    await expect(dialog).toBeVisible();
    await chooseSource(page, 'demo');

    healthy = false;
    await page.evaluate(() => { window.location.hash = '#/dashboard'; });
    await page.evaluate(() => { window.location.hash = '#/mesh'; });
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();
    await expect(page.getByText('Unhealthy', { exact: true })).toBeVisible();
    await expect(dialog).toHaveCount(0);
    await expect(page.locator('[data-action="mesh-create-invitation"]')).toHaveCount(0);
    expect(s.meshCalls.filter(c => typeof c === 'object')).toEqual([]);
});

test('real shell: Prepare for Project Mesh is neutral, typed/quiesced, refreshes readiness, and never auto-invites', async ({ page }) => {
    let readiness = [initializableSource()];
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        sourceReadiness: () => readiness,
        prepareResponse: body => {
            readiness = [readySource()];
            return { status: 'ok', result: 'prepared', source: readiness[0], observed: body.space_id };
        },
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Prepare for Project Mesh for demo' }).click();

    const modal = meshDialog(page, 'Prepare for Project Mesh');
    await expect(modal).toBeVisible();
    const confirm = modal.getByRole('button', { name: 'Prepare for Project Mesh', exact: true });
    // A neutral one-way maintenance step, never painted as destructive.
    await expect(confirm).toHaveAttribute('data-variant', 'primary');
    await expect(confirm).toBeDisabled();
    await typedConfirmation(modal).fill('demo');
    await expect(confirm).toBeDisabled();
    await modal.getByRole('checkbox', { name: /quiesced/ }).check();
    await expect(confirm).toBeEnabled();
    await confirm.click();
    await expect(modal).toBeHidden();
    await expect(page.getByText('Space prepared for Project Mesh.')).toBeVisible();
    await expect(page.getByText('Ready to create an invitation.').first()).toBeVisible();

    const prepareCalls = s.meshCalls.filter(call => call && call.action === 'prepare-source');
    expect(prepareCalls).toHaveLength(1);
    expect(prepareCalls[0].body).toEqual({
        confirm: true, space_id: 'demo', quiesced: true,
        expected_state_token: 'b'.repeat(64),
    });
    expect(s.meshCalls.filter(call => call && call.action === 'invitation')).toEqual([]);
});

test('real shell: Prepare and Resume have distinct space-specific accessible names', async ({ page }) => {
    await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        sourceReadiness: [initializableSource('alpha'), resumableSource('bravo')],
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.getByRole('button', { name: 'Prepare for Project Mesh for alpha', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Resume preparation for bravo', exact: true })).toBeVisible();
});

test('real shell: Join rejects an unrenderable expiry and recovers without losing the shell', async ({ page }) => {
    let preview = joinPreview();
    preview.preview.expires_at_ms = Number.MAX_SAFE_INTEGER;
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        previewResponse: () => preview,
    });
    await page.goto(`${ORIGIN}/#/mesh/join/invitation`);
    await page.locator('#meshAccCode').fill(JOIN_CODE);
    await expect(page.locator('#meshJoinSummary')).toContainText('could not validate');
    await expect(page.locator('#meshAccCode')).toHaveValue(JOIN_CODE);
    await expect(page.getByRole('heading', { name: 'Join a shared space' })).toBeVisible();
    await expect(page.locator('#meshAccSubmit')).toBeDisabled();
    expect(s.meshCalls.filter(call => call && ['space_create', 'accept', 'enroll'].includes(call.action))).toEqual([]);
    preview = joinPreview();
    await page.locator('#portalRefresh').click();
    await expect(page.locator('#meshJoinSummary')).toContainText('2027-01-15');
    await joinCheckbox(page, 'meshAccQuiesced').check();
    await expect(page.locator('#meshAccSubmit')).toBeEnabled();
    expect(errors).toEqual([]);
});

test('real shell: Join previews the code, requires quiescence, creates the signed space, then accepts', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        acceptResponse: { status: 'ok', pair_id: JOIN_PAIR, space_id: JOIN_SPACE, state: 'claimed' },
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Join a shared space' }).click();
    await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
    const pageHeading = page.getByRole('heading', { name: 'Join a shared space' });
    await expect(pageHeading).toBeVisible();
    await expect(pageHeading).toBeFocused();
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', PORTAL_BOOTSTRAP);
    await expect(page.locator('[data-mesh-join="react"]')).toHaveCount(REACT_ENTRY ? 1 : 0);
    await expect(page.getByRole('heading', { name: 'What happens next' })).toBeVisible();
    if (REACT_ENTRY) await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('font-family', /Instrument Sans/);
    const confirm = page.locator('#meshAccSubmit');
    await expect(confirm).toBeDisabled();
    await expect(page.locator('#portalRefresh')).toBeDisabled();
    await page.locator('#meshAccCode').fill(JOIN_CODE);
    await expect(page.locator('#portalRefresh')).toBeEnabled();
    await expect(page.locator('#meshJoinSummary')).toContainText(JOIN_SPACE);
    await expect(page.locator('#meshJoinSummary')).toContainText('will be created');
    await expect(page.locator('#meshJoinSummary')).toContainText('2027-01-15');
    const refreshPreview = page.waitForResponse(response => response.url().endsWith('/api/admin/mesh/invitation-preview'));
    await page.locator('#portalRefresh').click();
    await refreshPreview;
    await expect(page.locator('#meshAccCode')).toHaveValue(JOIN_CODE);
    await expect(page.locator('#meshJoinSummary')).toContainText(JOIN_SPACE);
    await expect(confirm).toHaveText('Create space & accept');
    await expect(confirm).toBeDisabled();
    await joinCheckbox(page, 'meshAccQuiesced').check();
    await expect(confirm).toBeEnabled();
    await confirm.click();
    await expect(page.locator('#meshJoinWait')).toBeVisible();

    const previews = s.meshCalls.filter(call => call && call.action === 'invitation-preview');
    expect(previews).toHaveLength(2);
    expect(previews[0].body).toEqual({ invitation: 'SIGNED_INVITATION_B64', source_endpoint: 'https://source.e2e' });
    expect(previews[1].body).toEqual(previews[0].body);
    const ordered = s.meshCalls.filter(call => call && (call.action === 'space_create' || call.action === 'accept'));
    expect(ordered.map(call => call.action)).toEqual(['space_create', 'accept']);
    // #2810: the join sends only the declared space_create arguments (no removed owner).
    expect(Object.keys(ordered[0].body).sort()).toEqual(['description', 'rules', 'space_id']);
    expect(ordered[1].body).toEqual({
        confirm: true,
        invitation: 'SIGNED_INVITATION_B64',
        quiesced: true,
        scopes: ['read'],
        secret: 'one-time-secret',
        source_endpoint: 'https://source.e2e',
        target_space_id: JOIN_SPACE,
    });
    expect(s.meshCalls.filter(call => call && call.action === 'enroll')).toEqual([]);
});

test('real shell: Join renders the server-frozen retry scopes through the checkbox controller bridge', async ({ page }) => {
    const preview = joinPreview('use_existing_blank_space');
    preview.target.reason_code = 'retry_claimed_accept';
    preview.target.can_accept_existing = false;
    preview.target.can_retry_accept = true;
    preview.target.pairing_state = 'claimed';
    preview.target.requested_scopes = ['read', 'commit'];
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        previewResponse: preview,
        acceptResponse: { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' },
    });
    await page.goto(`${ORIGIN}/#/mesh/join/invitation`);
    await page.locator('#meshAccCode').fill(JOIN_CODE);
    await expect(page.locator('#meshAccSubmit')).toHaveText('Retry accept');
    const commit = joinCheckbox(page, 'meshAccCommit');
    await expect(commit).toBeChecked();
    await expect(commit).toBeDisabled();
    const refresh = page.waitForResponse(r => r.url().endsWith('/invitation-preview'));
    await page.locator('#portalRefresh').click(); await refresh;
    await expect(commit).toBeChecked(); await expect(commit).toBeDisabled();
    await joinCheckbox(page, 'meshAccQuiesced').check();
    await expect(page.locator('#meshAccQuiesced')).toBeChecked();
    await page.locator('#meshAccSubmit').click();
    await expect(page.locator('#meshJoinWait')).toBeVisible();
    expect(s.meshCalls.filter(c => c?.action === 'space_create')).toHaveLength(0);
    expect(s.meshCalls.filter(c => c?.action === 'accept').map(c => c.body.scopes)).toEqual([['read', 'commit']]);
});

test('real shell: Join returns to its originating detail while accepting only the signed target', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        acceptResponse: { status: 'ok', pair_id: JOIN_PAIR, space_id: JOIN_SPACE, state: 'claimed' },
    });
    await page.goto(`${ORIGIN}/#/mesh/demo`);
    await page.getByRole('dialog', { name: 'demo' }).getByRole('button', { name: 'Join with an invitation code' }).click();
    await expect(page).toHaveURL(/#\/mesh\/join\/invitation\/demo$/);
    const back = page.getByRole('link', { name: 'Back to demo', exact: true });
    await expect(back).toHaveAttribute('href', '#/mesh/demo');
    if (REACT_ENTRY) {
        await page.keyboard.press('Tab');
        await page.locator('#meshJoinPageHeading').focus();
        await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('outline-style', 'solid');
        await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('outline-width', '2px');
        await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('outline-color', 'rgb(32, 134, 246)');
        const skip = page.locator('a[data-slot="skip-link"]');
        await skip.focus(); await skip.press('Enter');
        await expect(page.locator('#content')).toBeFocused();
        await expect(page.locator('#content')).toHaveCSS('outline-style', 'solid');
        await expect(page.locator('#content')).toHaveCSS('outline-width', '2px');
        await expect(page.locator('#content')).toHaveCSS('outline-color', 'rgb(32, 134, 246)');
        await expect(page).toHaveURL(/#\/mesh\/join\/invitation\/demo$/);
    }
    await page.locator('#meshAccCode').fill(JOIN_CODE);
    await expect(page.locator('#meshJoinSummary')).toContainText(JOIN_SPACE);
    const commit = joinCheckbox(page, 'meshAccCommit');
    await commit.check();
    await expect(commit).toBeChecked(); await expect(page.locator('#meshAccCommit')).toBeChecked();
    await commit.uncheck();
    await expect(commit).not.toBeChecked(); await expect(page.locator('#meshAccCommit')).not.toBeChecked();
    await commit.check();
    await expect(commit).toBeChecked(); await expect(page.locator('#meshAccCommit')).toBeChecked();
    const preview = page.waitForResponse(r => r.url().endsWith('/invitation-preview'));
    await page.locator('#portalRefresh').click(); await preview;
    await expect(commit).toBeChecked(); await expect(page.locator('#meshAccCommit')).toBeChecked();
    await joinCheckbox(page, 'meshAccQuiesced').check();
    await page.locator('#meshAccSubmit').click();
    await expect(page.locator('#meshJoinWait')).toBeVisible();
    const accepted = s.meshCalls.find(call => call && call.action === 'accept');
    expect(accepted.body.target_space_id).toBe(JOIN_SPACE);
    expect(accepted.body.scopes).toEqual(['read', 'commit']);
    if (REACT_ENTRY) {
        await page.keyboard.press('Tab'); await page.locator('#meshJoinStateHeading').focus();
        await expect(page.locator('#meshJoinStateHeading')).toHaveCSS('outline-style', 'solid');
        await expect(page.locator('#meshJoinStateHeading')).toHaveCSS('outline-width', '2px');
        await expect(page.locator('#meshJoinStateHeading')).toHaveCSS('outline-color', 'rgb(32, 134, 246)');
    }
    await back.click();
    await expect(page).toHaveURL(/#\/mesh\/demo$/);
    // The return context is the same workspace with that space selected.
    await expect(page.locator('#meshWorkspaceHeading')).toHaveText('Project Mesh');
    await expect(page.getByRole('dialog', { name: 'demo' })).toBeVisible();
});

test('real shell: closing Prepare during a delayed POST invalidates every late response side effect', async ({ page }) => {
    const delayed = deferred();
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        sourceReadiness: [initializableSource()],
        prepareResponse: () => delayed.promise,
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: /Prepare for Project Mesh/ }).click();
    const modal = meshDialog(page, 'Prepare for Project Mesh');
    await typedConfirmation(modal).fill('demo');
    await modal.getByRole('checkbox', { name: /quiesced/ }).check();
    await modal.getByRole('button', { name: 'Prepare for Project Mesh', exact: true }).click();
    await expect.poll(() => s.meshCalls.filter(call => call && call.action === 'prepare-source').length).toBe(1);
    const statusCallsBeforeLateResponse = s.meshCalls.filter(call => call === 'status').length;
    await page.keyboard.press('Escape');
    await expect(modal).toBeHidden();

    const completed = page.waitForResponse(response => response.url().endsWith('/api/admin/mesh/prepare-source'));
    delayed.resolve({ status: 'ok', result: 'prepared', source: readySource() });
    await completed;
    await page.waitForTimeout(50);
    await expect(page.getByText('Space prepared for Project Mesh.')).toHaveCount(0);
    expect(s.meshCalls.filter(call => call === 'status')).toHaveLength(statusCallsBeforeLateResponse);
    expect(s.meshCalls.filter(call => call && call.action === 'invitation')).toEqual([]);
});

test('real shell: invitation navigation and dismissal lock starts before POST and transfers to the one-time result', async ({ page }) => {
    const delayed = deferred();
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        invitationResponse: () => delayed.promise,
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Create invitation' }).click();
    const create = meshDialog(page, 'Create invitation');
    await chooseSource(page, 'demo');
    await create.getByRole('button', { name: 'Create invitation' }).click();
    await expect.poll(() => s.meshCalls.filter(call => call && call.action === 'invitation').length).toBe(1);
    // While the request may create a durable secret, no dismissal path closes
    // the dialog: Cancel is disabled, the close control and Escape are inert.
    await expect(create.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    await create.getByRole('button', { name: 'Close' }).click({ force: true });
    await page.keyboard.press('Escape');
    await expect(create).toBeVisible();

    await page.evaluate(() => { window.location.hash = '#/dashboard'; });
    await expect.poll(() => page.evaluate(() => window.location.hash)).toBe('#/mesh');

    delayed.resolve({
        status: 'ok', pair_id: 'pair_delayed', secret: 'DELAYED-SECRET',
        invitation: 'SIGNED_DELAYED_INVITATION', source_endpoint: 'https://source.e2e',
        source_fingerprint: FINGERPRINT,
    });
    const secret = meshDialog(page, 'Invitation created — save the code now');
    await expect(page.locator('#meshInvCode')).toBeVisible();
    await expect(page.locator('#meshInvCode')).not.toBeEmpty();
    await page.evaluate(() => { window.location.hash = '#/spaces'; });
    await expect.poll(() => page.evaluate(() => window.location.hash)).toBe('#/mesh');
    await expect(secret).toBeVisible();
    if (REACT_ENTRY) {
        await page.setViewportSize({ width: 390, height: 844 });
        await page.evaluate(() => {
            Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: () => Promise.reject(new Error('synthetic failure')) } });
            document.execCommand = () => false;
        });
        await secret.getByRole('button', { name: 'Copy invitation code' }).click();
        await expect(page.locator('[data-slot="toast-title"]')).toHaveText('Copy failed — select the value and copy manually');
        await expect(page.locator('[data-slot="toast-title"]')).toBeVisible();
        expect(await page.locator('[data-slot="toast-title"]').evaluate(el => !!el.closest('[aria-hidden="true"], [inert]'))).toBe(false);
        await expect(page.locator('#meshInvCode')).not.toBeEmpty();
    }
    // A stray press outside never discards the one-time code (only Escape
    // and the dialog's own controls dismiss it, as with the former modal).
    await page.mouse.click(4, 4);
    await expect(secret).toBeVisible();
    await expect(page.locator('#meshInvCode')).not.toBeEmpty();
    await secret.getByRole('button', { name: 'Close and clear the invitation code' }).click();
    await expect(secret).toHaveCount(0);
    await page.evaluate(() => { window.location.hash = '#/dashboard'; });
    await expect.poll(() => page.evaluate(() => window.location.hash)).toBe('#/dashboard');
});

for (const reason of ['populated_target', 'target_unavailable']) {
    test(`real shell: Join never offers a confirm for a populated or unreadable target (${reason})`, async ({ page }) => {
        const s = await routeShell(page, {
            permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
            previewResponse: joinPreview(reason),
        });
        await page.goto(`${ORIGIN}/#/mesh`);
        await page.getByRole('button', { name: 'Join a shared space' }).click();
        await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
        if (REACT_ENTRY) await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('font-family', /Instrument Sans/);
        await page.locator('#meshAccCode').fill(JOIN_CODE);
        await expect(page.locator('#meshJoinSummary .mesh-join-summary')).toBeVisible();
        await joinCheckbox(page, 'meshAccQuiesced').check();
        await expect(page.locator('#meshAccSubmit')).toBeDisabled();
        expect(s.meshCalls.filter(call => call && (call.action === 'accept' || call.action === 'space_create'))).toEqual([]);
        await page.getByRole('link', { name: 'Back to Project Mesh' }).click();
        await expect(page).toHaveURL(/#\/mesh$/);
    });
}

test('real shell: Join watches approval every 30 s while open, enrolls once, and is responsive', async ({ browser }, testInfo) => {
    test.setTimeout(playwrightTimeout(180_000));
    for (const theme of ['light', 'dark']) for (const viewport of JOIN_VISUAL_VIEWPORTS) {
        const context = await browser.newContext({ viewport: { width: viewport.width, height: viewport.height }, reducedMotion: 'reduce' });
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error));
        let approval = 'pending';
        const s = await routeShell(page, {
            permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
            acceptResponse: { status: 'ok', pair_id: JOIN_PAIR, space_id: JOIN_SPACE, state: 'claimed' },
            approvalResponse: () => ({ status: 'ok', pair_id: JOIN_PAIR, state: 'claimed', approval }),
        });
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        await page.clock.install();
        await page.goto(`${ORIGIN}/#/mesh`);
        await page.getByRole('button', { name: 'Join a shared space' }).click();
        await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
        await page.locator('#meshAccCode').fill(JOIN_CODE);
        await expect(page.locator('#meshJoinSummary')).toContainText('will be created');
        if (REACT_ENTRY) {
            await expect(page.locator('[data-mesh-join="react"]')).not.toHaveAttribute('data-hm-theme', 'light');
            await expect(page.locator('[data-mesh-control] [role="checkbox"]')).toHaveCount(2);
            await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
            const expectedColor = await page.locator('.hm-mesh-join').evaluate(el => getComputedStyle(el).color);
            await expect(page.locator('#meshJoinPageHeading')).toHaveCSS('color', expectedColor);
            await expect(page.getByRole('heading', { name: 'Review invitation', exact: true })).toHaveCSS('color', expectedColor);
            expect(await smallTouchTargets(page, '.hm-mesh-join button, .hm-mesh-join a, .hm-mesh-join [data-mesh-control] label')).toEqual([]);
        }
        await joinCheckbox(page, 'meshAccQuiesced').check();
        const layout = await page.locator('.mesh-join-layout').evaluate(el => ({
            columns: getComputedStyle(el).gridTemplateColumns.split(' ').length,
            client: el.clientWidth,
            scroll: el.scrollWidth,
        }));
        expect(layout.scroll).toBeLessThanOrEqual(layout.client);
        expect(layout.columns).toBe(viewport.width <= 900 ? 1 : 2);
        await page.evaluate(() => {
            const content = document.querySelector('#content');
            if (content) content.scrollTop = 0;
            window.scrollTo(0, 0);
        });
        await page.screenshot({ path: testInfo.outputPath(`mesh-join-review-${viewport.name}-${theme}.png`), fullPage: true });
        await page.locator('#meshAccSubmit').click();
        await expect(page.locator('#meshJoinWait')).toBeVisible();
        const approvals = () => s.meshCalls.filter(call => call && call.action === 'approval').length;
        expect(approvals()).toBe(0);

        const toolbarRefresh = page.waitForResponse(r => r.url().includes('/api/admin/mesh/approval/'));
        await page.locator('#portalRefresh').click();
        await toolbarRefresh;
        await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
        await expect(page.locator('#meshJoinWait')).toBeVisible();
        await expect(page.locator('#meshJoinStatus')).toContainText('Not approved yet');
        await expect(page.locator('#portalRefresh')).toBeEnabled();
        expect(approvals()).toBe(1);

        await page.clock.runFor(30_000);
        await expect.poll(approvals).toBe(2);
        await expect(page.locator('#meshJoinStatus')).toContainText('Not approved yet');
        await page.screenshot({ path: testInfo.outputPath(`mesh-join-waiting-${viewport.name}-${theme}.png`), fullPage: true });

        const manual = page.waitForResponse(r => r.url().includes('/api/admin/mesh/approval/'));
        await page.getByRole('button', { name: 'Check now' }).click();
        await manual;
        if (REACT_ENTRY) await expect(page.locator('#meshJoinStateHeading')).toHaveCSS('font-family', /Instrument Sans/);
        await expect(page.getByRole('button', { name: 'Check now' })).toBeEnabled();
        expect(approvals()).toBe(3);

        approval = 'approved';
        await page.clock.runFor(30_000);
        await expect(page.locator('#meshJoinStatus')).toContainText('Enrollment complete');
        await expect(page.locator('#meshJoinAcks')).toHaveText('Acknowledgements: complete');
        const metrics = await page.evaluate(() => ({
            client: document.documentElement.clientWidth,
            scroll: document.documentElement.scrollWidth,
        }));
        expect(metrics.scroll).toBeLessThanOrEqual(metrics.client);
        await page.screenshot({ path: testInfo.outputPath(`mesh-join-complete-${viewport.name}-${theme}.png`), fullPage: true });

        await page.clock.runFor(20 * 60_000);
        expect(approvals()).toBe(4);
        expect(s.meshCalls.filter(call => call && call.action === 'enroll')).toEqual([
            { action: 'enroll', body: { confirm: true, pair_id: JOIN_PAIR } },
        ]);
        expect(errors).toEqual([]);
        await context.close();
    }
});

test('real shell: returning from the Join watch stops checks and reloads Mesh status', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        acceptResponse: { status: 'ok', pair_id: JOIN_PAIR, space_id: JOIN_SPACE, state: 'claimed' },
    });
    await page.clock.install();
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Join a shared space' }).click();
    await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
    await page.locator('#meshAccCode').fill(JOIN_CODE);
    await expect(page.locator('#meshJoinSummary')).toContainText('will be created');
    await joinCheckbox(page, 'meshAccQuiesced').check();
    await page.locator('#meshAccSubmit').click();
    await expect(page.locator('#meshJoinWait')).toBeVisible();
    const statusCalls = s.meshCalls.filter(call => call === 'status').length;
    await page.getByRole('link', { name: 'Back to Project Mesh' }).click();
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect.poll(() => s.meshCalls.filter(call => call === 'status').length).toBe(statusCalls + 1);
    await page.clock.runFor(16 * 60_000);
    expect(s.meshCalls.filter(call => call && call.action === 'approval')).toEqual([]);
    expect(s.meshCalls.filter(call => call && call.action === 'enroll')).toEqual([]);
});

test('real shell: a Prepare dialog stale after route refresh causes zero POST', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        sourceReadiness: [initializableSource()],
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Prepare for Project Mesh for demo' }).click();
    const modal = meshDialog(page, 'Prepare for Project Mesh');
    await typedConfirmation(modal).fill('demo');
    await modal.getByRole('checkbox', { name: /quiesced/ }).check();

    // The route refresh disposes the dialog with its mount: its confirm and
    // typed attestation never carry over to the refreshed workspace.
    await page.evaluate(() => { window.location.hash = '#/dashboard'; });
    await page.evaluate(() => { window.location.hash = '#/mesh'; });
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();
    await expect(modal).toHaveCount(0);
    await page.getByRole('button', { name: 'Prepare for Project Mesh for demo' }).click();
    await expect(typedConfirmation(modal)).toHaveValue('');
    await expect(modal.getByRole('checkbox', { name: /quiesced/ })).not.toBeChecked();
    await expect(modal.getByRole('button', { name: 'Prepare for Project Mesh', exact: true })).toBeDisabled();
    expect(s.meshCalls.filter(call => call && call.action === 'prepare-source')).toEqual([]);
    expect(s.meshCalls.filter(call => call && call.action === 'invitation')).toEqual([]);
});

test('real shell: Mesh nav is absent when the instance has no Mesh capability, present for an admin session when it does', async ({ page }) => {
    await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: false });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('.sidebar a[data-nav="dashboard"]')).toBeVisible();
    await page.waitForTimeout(200); // load-time capability probe settles
    await expect(page.locator('.sidebar a[data-nav="mesh"]')).toHaveCount(0);
});

test('real shell: Mesh nav is absent for a non-admin session even when Mesh is enabled (never a disabled control)', async ({ page }) => {
    await routeShell(page, { permissions: ['read', 'write', 'manage'], meshEnabled: true });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await page.waitForTimeout(200);
    await expect(page.locator('.sidebar a[data-nav="mesh"]')).toHaveCount(0);
});

test('real shell: Mesh nav appears for an admin session, and #/mesh renders via real hash routing', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        pairings: [{ pair_id: 'pair_issued', role: 'source', state: 'issued', space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'] }],
    });
    await page.goto(`${ORIGIN}/#/dashboard`);
    const meshNav = page.locator('.sidebar a[data-nav="mesh"]');
    await expect(meshNav).toBeVisible();
    expect(s.meshCalls.filter(c => c === 'availability').length).toBeGreaterThan(0);
    expect(s.meshCalls.filter(c => c === 'status')).toHaveLength(0);
    await meshNav.click();
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();
    await expect(page.getByText(FINGERPRINT)).toBeVisible();
    // #1875: one actionable list. The pairing's action appears once, in
    // Needs your attention; the space row summarises it without a duplicate.
    await expect(page.locator('[data-pair-id="pair_issued"]')).toHaveCount(1);
    await expect(page.getByRole('table', { name: 'Mesh spaces' })).toContainText('1 needs attention');
    expect(s.meshCalls.filter(c => c === 'status').length).toBeGreaterThan(0);
});

test('real shell: a cleared invitation canary is absent from the DOM and screenshot', async ({ page }, testInfo) => {
    const invitationCanary = 'P10-5-INVITATION-CANARY';
    const privateKeyCanary = 'ed25519-private:v1:P10-5-PRIVATE-KEY-CANARY';
    const snapshotCanary = 'P10-5-SNAPSHOT-CANARY';
    await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        invitationSecret: invitationCanary,
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await page.getByRole('button', { name: 'Create invitation' }).click();
    await chooseSource(page, 'demo');
    await meshDialog(page, 'Create invitation').getByRole('button', { name: 'Create invitation' }).click();
    const codeEl = page.locator('#meshInvCode');
    await expect(codeEl).toBeVisible();
    const code = await codeEl.textContent();
    expect(JSON.parse(Buffer.from(code, 'base64url').toString('utf8')).secret).toBe(invitationCanary);

    // Dismiss via the dialog's close control WITHOUT acknowledging — the
    // controller's dismissal must still run the teardown.
    await meshDialog(page, 'Invitation created — save the code now')
        .getByRole('button', { name: 'Close and clear the invitation code' }).click();
    await page.getByRole('button', { name: 'Create invitation' }).click(); // reopen to inspect a fresh dialog state
    await expect(meshDialog(page, 'Create invitation')).toBeVisible();
    await expect(page.locator('#meshInvCode')).toHaveCount(0); // prior secret DOM is gone, not resurrected
    const afterClear = await page.content();
    for (const canary of [invitationCanary, privateKeyCanary, snapshotCanary]) {
        expect(afterClear).not.toContain(canary);
    }
    const screenshot = testInfo.outputPath('mesh-invitation-cleared.png');
    await page.screenshot({ path: screenshot, fullPage: true });
    expect(fs.readFileSync(screenshot).includes(Buffer.from(invitationCanary))).toBe(false);
});

test('real shell: keyboard modal and mobile-drawer flows retain visible, recoverable focus', async ({ browser }) => {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
    const page = await context.newPage();
    await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.locator('#sidebarMenuToggle')).toBeVisible();
    // Interact once the workspace has its status, as an operator would.
    await expect(page.getByRole('heading', { name: 'This instance' })).toBeVisible();

    // A keyboard user can open the narrow-screen drawer, reaches its first
    // link, and Escape returns them to the visible Menu toggle.
    // React: #sidebarMenuToggle wraps the DS trigger, which opens the modal Primary drawer.
    const drawerToggle = page.locator(REACT_ENTRY ? '#sidebarMenuToggle button' : '#sidebarMenuToggle');
    await drawerToggle.focus();
    await page.keyboard.press('Enter');
    await expect(drawerToggle).toHaveAttribute('aria-expanded', 'true');
    if (REACT_ENTRY) {
        const drawer = page.getByRole('dialog', { name: 'Primary' });
        await expect(drawer).toBeVisible();
        await expect(drawer.locator('a[data-nav]').first()).toBeVisible();
        expect(await drawer.evaluate(node => node.contains(document.activeElement))).toBe(true);
    } else {
        await expect(page.locator('#sidebar')).toHaveClass(/sidebar--drawer-open/);
        await expect(page.locator('#sidebar a.nav-item').first()).toBeFocused();
    }
    await page.keyboard.press('Escape');
    await expect(drawerToggle).toHaveAttribute('aria-expanded', 'false');
    await expect(drawerToggle).toBeFocused();

    // Enter opens the real dialog.  Escape activates the dialog's normal
    // close action (rather than merely hiding it) and restores caller focus.
    const create = page.getByRole('button', { name: 'Create invitation' });
    await create.focus();
    await expect(create).toBeFocused();
    await page.keyboard.press('Enter');
    const dialog = meshDialog(page, 'Create invitation');
    await expect(dialog).toBeVisible();
    expect(await dialog.evaluate(node => node.contains(document.activeElement))).toBe(true);
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(create).toBeFocused();
    expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
    await context.close();
});

const VISUAL_VIEWPORTS = [
    { name: 'desktop', width: 1440, height: 900 },
    { name: 'tablet', width: 768, height: 1024 },
    { name: 'mobile', width: 390, height: 844 },
];

const JOIN_VISUAL_VIEWPORTS = [
    ...VISUAL_VIEWPORTS,
    // The browser's 720×450 CSS viewport is the desktop layout at 200% zoom.
    { name: 'desktop-200-percent', width: 720, height: 450 },
];

const VISUAL_MESH_STATES = [
    { name: 'disabled', meshEnabled: false },
    { name: 'empty', meshEnabled: true },
    { name: 'issued', meshEnabled: true, pairingState: 'issued' },
    { name: 'claimed', meshEnabled: true, pairingState: 'claimed' },
    { name: 'approving', meshEnabled: true, pairingState: 'approved' },
    { name: 'transferring', meshEnabled: true, pairingState: 'transferring' },
    { name: 'awaiting-acks', meshEnabled: true, pairingState: 'awaiting_acks' },
    { name: 'active', meshEnabled: true, pairingState: 'active' },
    { name: 'expired', meshEnabled: true, pairingState: 'expired' },
    { name: 'cancelled', meshEnabled: true, pairingState: 'cancelled' },
    { name: 'refused', meshEnabled: true, pairingState: 'refused' },
    { name: 'unsafe', meshEnabled: true, meshHealthy: false },
    { name: 'blocked-recovery', meshEnabled: true, pairingState: 'blocked_recovery' },
];

test('real shell: every material Mesh state is responsive across the required viewports and themes', async ({ browser }, testInfo) => {
    // This matrix opens 78 independently routed pages per theme and records
    // screenshots. Keep its timeout scoped to this deliberately exhaustive probe.
    test.setTimeout(playwrightTimeout(360_000));
    for (const theme of ['light', 'dark']) for (const state of VISUAL_MESH_STATES) {
        for (const viewport of VISUAL_VIEWPORTS) {
            const context = await browser.newContext({ viewport: { width: viewport.width, height: viewport.height }, reducedMotion: 'reduce' });
            const page = await context.newPage();
            const pairings = state.pairingState ? [{
                pair_id: `pair_${state.name}`, role: 'source', state: state.pairingState,
                space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'],
                next_action: state.pairingState === 'blocked_recovery' ? 'resume' : undefined,
                phase: state.pairingState === 'blocked_recovery' ? 'network_failure' : undefined,
                target_fingerprint: 'hm1:' + 'd'.repeat(64), target_endpoint: 'https://a-very-long-target-endpoint.example.e2e/api/admin/mesh',
            }] : [];
            const errors = [];
            page.on('pageerror', error => errors.push(error));
            await routeShell(page, {
                permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: state.meshEnabled,
                meshHealthy: state.meshHealthy ?? true, pairings,
                members: { status: 'ok', space_id: 'demo', membership_epoch: 3, members: [
                    { node_id: 'node0', display_name: 'local', endpoint: 'https://source.e2e', fingerprint: FINGERPRINT, scopes: null },
                    { node_id: 'node1', display_name: '', endpoint: 'https://a-very-long-target-endpoint.example.e2e/api/admin/mesh', fingerprint: 'hm1:' + 'd'.repeat(64), scopes: ['read'] },
                ] },
            });
            await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
            expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
            for (const route of ['#/mesh', '#/mesh/demo']) {
                await page.goto(`${ORIGIN}/${route}`);
                await expect(page.locator('#meshWorkspaceHeading')).toHaveText('Project Mesh');
                await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
                await expect(page.getByText(/Loading Mesh status|Loading members/)).toHaveCount(0);
                const workspace = page.locator('[data-mesh-workspace="react"]');
                await expect(workspace).toHaveCount(1);
                const expectedColor = await workspace.evaluate(el => getComputedStyle(el).color);
                await expect(page.locator('#meshWorkspaceHeading')).toHaveCSS('color', expectedColor);
                const metrics = await page.evaluate(() => ({
                    client: document.documentElement.clientWidth,
                    scroll: document.documentElement.scrollWidth,
                }));
                expect(metrics.scroll).toBeLessThanOrEqual(metrics.client);
                const controls = '[data-mesh-workspace] button, [data-mesh-workspace] a, [data-slot="drawer-popup"] button, [data-slot="drawer-popup"] a';
                const clippedControls = await page.evaluate(selector => {
                    const viewportRight = document.documentElement.clientWidth;
                    return [...document.querySelectorAll(selector)]
                        .filter(el => {
                            if (el.closest('.hm-mesh-table')) return false; // a wide table scrolls inside its own region
                            const style = getComputedStyle(el);
                            const rect = el.getBoundingClientRect();
                            return style.display !== 'none' && rect.width > 0 && rect.height > 0
                                && (rect.left < -0.5 || rect.right > viewportRight + 0.5);
                        })
                        .map(el => el.outerHTML.slice(0, 160));
                }, controls);
                expect(clippedControls).toEqual([]);
                expect(await smallTouchTargets(page, '[data-mesh-workspace] button, [data-mesh-workspace] a')).toEqual([]);
                // Drawer controls are hit-tested where the operator sees them:
                // scrolled into the drawer's own scroll area, not under its footer.
                const drawerControls = '[data-slot="drawer-popup"] :is(button, a)';
                for (let index = 0; index < await page.locator(drawerControls).count(); index += 1) {
                    await page.locator(drawerControls).nth(index).evaluate(el => el.scrollIntoView({ block: 'center' }));
                    expect(await smallTouchTargets(page, `${drawerControls} >> nth=${index}`)).toEqual([]);
                }
                const drawer = page.getByRole('dialog', { name: 'demo' });
                if (route === '#/mesh/demo' && state.meshEnabled) {
                    await expect(drawer).toBeVisible();
                    // Detail stays inside the viewport at every width.
                    const box = await page.locator('[data-slot="drawer-popup"]').boundingBox();
                    expect(box.x).toBeGreaterThanOrEqual(-0.5);
                    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width + 0.5);
                } else {
                    await expect(drawer).toHaveCount(0);
                }
                await page.screenshot({ path: testInfo.outputPath(`mesh-${state.name}-${route === '#/mesh' ? 'workspace' : 'drawer'}-${viewport.name}-${theme}.png`), fullPage: true });
            }
            expect(errors).toEqual([]);
            await context.close();
        }
    }
});

test('real shell: #1875 one Mesh workspace replaces the overview, tabs and repeated lists, with a deep-linked space drawer', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        sourceReadiness: [readySource('demo'), initializableSource('alpha')],
        pairings: [
            { pair_id: 'pair_old', role: 'source', state: 'expired', space_id: 'demo', updated_at_ms: 1_800_000_000_000, granted_scopes: ['read'] },
            { pair_id: 'pair_new', role: 'source', state: 'claimed', space_id: 'demo', updated_at_ms: 1_800_000_100_000, granted_scopes: ['read'],
                invitation_digest: 'sha256:' + 'e'.repeat(64) },
            { pair_id: 'pair_remote', role: 'target', state: 'active', space_id: 'remote', updated_at_ms: 1_800_000_050_000, granted_scopes: ['read'] },
        ],
        members: { status: 'ok', space_id: 'demo', membership_epoch: 2, members: [
            { node_id: 'node0', display_name: 'local', endpoint: 'https://source.e2e', fingerprint: FINGERPRINT, scopes: null },
        ] },
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();
    for (const name of ['This instance', 'Needs your attention', 'Spaces']) {
        await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
    }
    // Retired duplicates: no All pairings / Invitation sources lists, no tabs.
    await expect(page.getByRole('heading', { name: 'All pairings' })).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Invitation sources' })).toHaveCount(0);
    await expect(page.getByRole('tab')).toHaveCount(0);
    // Each actionable pairing has one set of controls; settled pairings have none outside their space.
    await expect(page.locator('[data-pair-id="pair_new"]')).toHaveCount(2); // Approve and Cancel, once
    await expect(page.locator('[data-pair-id="pair_old"], [data-pair-id="pair_remote"]')).toHaveCount(0);
    // One row per space: readiness ∪ pairings, sorted, with the latest pairing.
    const spaces = page.getByRole('table', { name: 'Mesh spaces' });
    await expect(spaces.getByRole('row')).toHaveCount(4);
    await expect(spaces.getByRole('link')).toHaveText(['alpha', 'demo', 'remote']);
    const demoRow = spaces.getByRole('row').filter({ has: page.getByRole('link', { name: 'demo', exact: true }) });
    await expect(demoRow).toContainText('claimed');
    await expect(demoRow).toContainText('2 sessions · 1 needs attention');
    await expect(spaces.getByRole('row').filter({ hasText: 'remote' })).toContainText('Not reported');
    expect(s.meshCalls.filter(call => call && call.action === 'members')).toEqual([]);

    await demoRow.getByRole('link', { name: 'demo', exact: true }).click();
    await expect(page).toHaveURL(/#\/mesh\/demo$/);
    const drawer = page.getByRole('dialog', { name: 'demo' });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByRole('heading', { name: 'Pairing history' })).toBeVisible();
    const history = drawer.getByRole('list', { name: 'Pairing history' });
    await expect(history.getByRole('listitem')).toHaveCount(2);
    await expect(history.getByRole('listitem').first()).toContainText('claimed');
    // Diagnostics are on demand.
    await expect(drawer.getByText('sha256:' + 'e'.repeat(64))).toBeHidden();
    await drawer.getByRole('button', { name: 'Diagnostics' }).first().click();
    await expect(drawer.getByText('sha256:' + 'e'.repeat(64))).toBeVisible();
    await expect(drawer.getByRole('heading', { name: 'Signed policy export' })).toBeVisible();
    await expect(drawer.locator('button', { hasText: /policy/i })).toHaveCount(0);
    expect(s.meshCalls.filter(call => call && call.action === 'members')).toEqual([{ action: 'members', spaceId: 'demo' }]);

    // A dialog opened from the drawer nests in it and lists ready sources only.
    await drawer.getByRole('button', { name: 'Create invitation' }).click();
    const create = meshDialog(page, 'Create invitation');
    await expect(create.getByRole('combobox', { name: 'Ready source space' })).toHaveText(/demo/);
    await create.getByRole('combobox', { name: 'Ready source space' }).click();
    await expect(page.getByRole('option')).toHaveText(['demo']);
    await page.keyboard.press('Escape');
    await page.keyboard.press('Escape');
    await expect(create).toHaveCount(0);
    await expect(drawer).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect(drawer).toHaveCount(0);

    // An invalid deep link opens the drawer with an explicit refusal and no read.
    await page.goto(`${ORIGIN}/#/mesh/${encodeURIComponent('bad id!')}`);
    await expect(page.getByRole('dialog').getByText('Invalid space id')).toBeVisible();
    expect(s.meshCalls.filter(call => call && call.action === 'members')).toHaveLength(1);
});

test('real shell: a destructive Mesh action keeps the confirm button disabled until the typed space id matches', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        pairings: [{ pair_id: 'pair_evict', role: 'source', state: 'approved', space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'] }],
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    // One actionable list (#1875): the action is offered once.
    await expect(page.locator('[data-pair-id="pair_evict"][data-mesh-action="evict"]')).toHaveCount(1);
    await page.locator('[data-pair-id="pair_evict"][data-mesh-action="evict"]').click();
    const dialog = meshDialog(page, 'Evict');
    const confirmBtn = dialog.getByRole('button', { name: 'Evict', exact: true });
    await expect(confirmBtn).toBeVisible();
    await expect(confirmBtn).toHaveAttribute('data-variant', 'danger');
    await expect(confirmBtn).toBeDisabled();
    await typedConfirmation(dialog).fill('wrong-space');
    await expect(confirmBtn).toBeDisabled();
    await typedConfirmation(dialog).fill('demo');
    await expect(confirmBtn).toBeEnabled();
    await dialog.getByRole('textbox', { name: 'Reason (for the audit trail, optional)' }).fill('  peer retired  ');
    await confirmBtn.click();
    await expect(page.getByText('Evict succeeded')).toBeVisible();
    expect(s.meshCalls.filter(call => call === 'evict')).toHaveLength(1);
});

test('real shell: #/mesh/<space-id> opens the space drawer with real numeric fields (membership epoch, member count) without throwing', async ({ page }) => {
    const s = await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        pairings: [{ pair_id: 'pair_active', role: 'source', state: 'active', space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'] }],
        members: {
            status: 'ok', space_id: 'demo', membership_epoch: 4,
            members: [{ node_id: 'node0', display_name: '', endpoint: '', fingerprint: '', scopes: null }],
        },
    });
    const errors = [];
    page.on('pageerror', err => errors.push(err));
    await page.goto(`${ORIGIN}/#/mesh/demo`);
    const drawer = page.getByRole('dialog', { name: 'demo' });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByText('Membership epoch')).toBeVisible();
    await expect(drawer.locator('dl div', { hasText: 'Membership epoch' })).toContainText('4');
    await expect(drawer.locator('dl div', { hasText: 'Active members' })).toContainText('1');
    // Members, joined enrichment fields, in the same drawer (no tab).
    const members = drawer.getByRole('list', { name: 'Active members' });
    await expect(members.getByRole('listitem')).toHaveCount(1);
    await expect(members).toContainText('No display name');
    await expect(members).toContainText('full (unrestricted)');
    expect(s.meshCalls.filter(call => call && call.action === 'members')).toEqual([{ action: 'members', spaceId: 'demo' }]);

    // Closing the drawer returns to the workspace route; no members re-read.
    await drawer.getByRole('button', { name: 'Close space details' }).click();
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect(drawer).toHaveCount(0);
    expect(s.meshCalls.filter(call => call && call.action === 'members')).toHaveLength(1);
    expect(errors).toEqual([]);
});

test('real shell: bounded Mesh diagnostics are visibly partial and never fabricate exhaustive empty history', async ({ page }) => {
    await routeShell(page, {
        permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
        pairings: [],
        pairingsTruncated: true,
        members: {
            status: 'ok', space_id: 'demo', membership_epoch: 0,
            members: [{ node_id: 'node0', display_name: 'local', endpoint: '', fingerprint: '', scopes: null }],
            pairing_metadata_truncated: true,
        },
    });
    await page.goto(`${ORIGIN}/#/mesh`);
    await expect(page.getByText('Pairing history is truncated')).toBeVisible();
    await expect(page.getByText('No action in the loaded slice')).toBeVisible();
    await expect(page.getByText('Nothing needs attention')).toHaveCount(0);
    await expect(page.getByRole('table', { name: 'Mesh spaces' })).toContainText('None in the loaded slice');
    await expect(page.getByText('No pairing', { exact: true })).toHaveCount(0);

    await page.goto(`${ORIGIN}/#/mesh/demo`);
    const drawer = page.getByRole('dialog', { name: 'demo' });
    await expect(drawer.getByText('Loaded pairing sessions')).toBeVisible();
    await expect(drawer.getByText('No session for this space in the loaded slice.')).toBeVisible();
    await expect(drawer.getByText('Pairing metadata is truncated')).toBeVisible();
    await expect(drawer.getByText(/pairing-derived actions may be missing/)).toBeVisible();
    // Membership stays authoritative: the member is shown, not "No active members".
    await expect(drawer.getByRole('list', { name: 'Active members' })).toContainText('local');
    await expect(drawer.getByText('No active members.')).toHaveCount(0);
});

test('real shell: the guided Join deep route renders in the Mesh shell and returns to Mesh', async ({ page }) => {
    await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true });
    await page.goto(`${ORIGIN}/#/mesh/join/invitation`);

    await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
    await expect(page.getByRole('heading', { name: 'Join a shared space' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'What happens next' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Back to Project Mesh' })).toHaveAttribute('href', '#/mesh');

    await page.getByRole('link', { name: 'Back to Project Mesh' }).click();
    await expect(page).toHaveURL(/#\/mesh$/);
    await expect(page.getByRole('heading', { name: 'Project Mesh' })).toBeVisible();

    // The nested route must not consume the valid space id "join".
    await page.goto(`${ORIGIN}/#/mesh/join`);
    await expect(page.getByRole('dialog', { name: 'join', exact: true })).toBeVisible();
});

test('real shell: a direct Join route fails closed when Mesh is unavailable', async ({ page }) => {
    const s = await routeShell(page, { permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: false });
    await page.goto(`${ORIGIN}/#/mesh/join/invitation`);
    await expect(page).toHaveURL(/#\/mesh\/join\/invitation$/);
    await expect(page.getByRole('link', { name: 'Back to Project Mesh' })).toBeVisible();
    await expect(page.getByText(/Mesh status is stale or unavailable/)).toBeVisible();
    if (REACT_ENTRY) await expect(page.locator('.hm-mesh-join [role=alert]')).toContainText('Mesh status is stale or unavailable');
    await expect(page.locator('#meshAccSubmit')).toHaveCount(0);
    expect(s.meshCalls.filter(call => call && (call.action === 'accept' || call.action === 'space_create'))).toEqual([]);
});

// #1877 R3-F7: refreshing the open detail drawer must not dismiss an outcome.
for (const action of ['evict', 'prepare']) {
    test(`real shell: ${action} outcome survives the Mesh detail drawer refresh`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The React toast owner is under test');
        let readiness = [initializableSource()];
        const s = await routeShell(page, {
            permissions: ['read', 'write', 'manage', 'admin'], meshEnabled: true,
            pairings: [{ pair_id: 'pair_evict', role: 'source', state: 'approved', space_id: 'demo', updated_at_ms: Date.now(), granted_scopes: ['read'] }],
            sourceReadiness: () => readiness,
            prepareResponse: () => { readiness = [readySource()]; return { status: 'ok', result: 'prepared', source: readiness[0] }; },
        });
        await page.goto(`${ORIGIN}/#/mesh/demo`);
        const drawer = meshDialog(page, 'demo');
        await expect(drawer).toBeVisible();
        if (action === 'evict') {
            await drawer.locator('[data-pair-id="pair_evict"][data-mesh-action="evict"]').click();
            const confirm = meshDialog(page, 'Evict');
            await typedConfirmation(confirm).fill('demo');
            await confirm.getByRole('button', { name: 'Evict', exact: true }).click();
        } else {
            await drawer.getByRole('button', { name: 'Prepare for Project Mesh for demo' }).click();
            const confirm = meshDialog(page, 'Prepare for Project Mesh');
            await typedConfirmation(confirm).fill('demo');
            await confirm.getByRole('checkbox', { name: /quiesced/ }).check();
            await confirm.getByRole('button', { name: 'Prepare for Project Mesh', exact: true }).click();
        }
        const notice = page.getByText(action === 'evict' ? 'Evict succeeded' : 'Space prepared for Project Mesh.', { exact: true });
        await expect(notice).toBeVisible();
        await expect.poll(() => s.meshCalls.filter(call => call === 'status').length).toBeGreaterThan(1);
        // The prior bug inserted the toast, then closed it during the async remount.
        await page.waitForTimeout(1500);
        await expect(meshDialog(page, 'demo')).toBeVisible();
        await expect(notice).toBeVisible();
        if (action === 'evict') {
            await meshDialog(page, 'demo').getByRole('button', { name: 'Close', exact: true }).click();
            await expect(page).toHaveURL(/#\/mesh$/);
            await page.locator('a[href="#/mesh/demo"]').first().click();
            await expect(meshDialog(page, 'demo')).toBeVisible();
            await expect(notice).toHaveCount(0);
        }
    });
}
