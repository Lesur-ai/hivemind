// #1195 legacy compatibility host on the real React Portal (root entry +
// admin-api.js + legacy-host.js + admin-app.js + every view module) with the
// synthetic Portal API. Contract: DESIGN/hivemind/ADMIN_LEGACY_HOST.md.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, REACT_ENTRY, routePortal } from './fixtures/portal-634.mjs';

const CONTRACT = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests/fixtures/admin_legacy_host_v1.json'), 'utf8'));
// The synthetic API serves one accessible space, `demo`.
// Account and the operator screens require a browser session. Their route witnesses live in admin_identity_routes_1682.spec.mjs.
// The browser uses the readable demo space for the scoped compatibility sample.
const demoRoute = hash => hash.replace('/alpha', '/demo').replace('space=alpha', 'space=demo');
const SAMPLES = CONTRACT.routes.filter(row => row.view && !['account', 'identity', 'tenants', 'memory-operations'].includes(row.view))
    .flatMap(row => row.samples.map(sample => {
        const [target, view] = CONTRACT.route_handoffs[sample]
            || (sample === '#/operator' ? ['#/operator/configuration', 'configuration'] : [sample, row.view]);
        return [demoRoute(sample), demoRoute(target), view];
    }));

async function signedIn(page) {
    const state = await routePortal(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('.identity-name')).toHaveText('qa-agent');
    return state;
}

const routeMounts = page => page.evaluate(() => HivemindLegacyHost.activeMounts()
    .filter(mount => mount.kind === 'route').map(mount => mount.view));

test('every legacy route mounts exactly once through the host, without duplicate IDs', async ({ page }) => {
    const state = await signedIn(page);
    // Exactly one bootstrap: the shell of the entry under test (#1196).
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', REACT_ENTRY ? 'react-shell' : 'legacy-shell');
    for (const [hash, target, view] of SAMPLES) {
        await page.evaluate(target => { location.hash = target; }, hash);
        // #1872 keeps global Consolidation and moves its scoped alias to the
        // single Space Activity monitor. The historical host fixture still
        // records the legacy renderer; assert the approved public handoff too.
        if (hash !== target) await expect(page).toHaveURL(ORIGIN + '/' + target);
        const scopedConsolidation = hash === '#/consolidation/demo';
        await expect.poll(() => routeMounts(page), { message: hash }).toEqual([scopedConsolidation ? 'space-detail' : view]);
        if (scopedConsolidation || target === '#/spaces/demo/activity') {
            await expect(page).toHaveURL(ORIGIN + '/' + target);
            await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
        }
        const duplicates = await page.evaluate(() => {
            const ids = [...document.querySelectorAll('[id]')].map(element => element.id);
            return [...new Set(ids.filter((id, index) => ids.indexOf(id) !== index))];
        });
        expect(duplicates, hash).toEqual([]);
        expect(await page.locator('#adminModal').count(), hash).toBeLessThanOrEqual(1);
    }
    expect(state.errors).toEqual([]);
});

test('a scoped Operations bookmark fails closed for an unavailable space', async ({ page }) => {
    const state = await routePortal(page);
    const bookmark = '#/operator/operations?window=24h&space=alpha';
    const [target, view] = CONTRACT.route_handoffs[bookmark];
    await page.goto(ORIGIN + '/' + bookmark);
    await expect(page).toHaveURL(ORIGIN + '/' + target);
    await expect.poll(() => routeMounts(page)).toEqual([view]);
    await expect(page.getByText('Could not load space', { exact: true })).toBeVisible();
    await expect(page.locator('#dashOperations, [data-operation-row]')).toHaveCount(0);
    expect(state.reads('space_info').map(call => call.arguments.space_id)).toContain('alpha');
    expect(state.calls.filter(call => call.arguments?.space_id).every(call => call.arguments.space_id === 'alpha')).toBe(true);
    expect(state.reads('space_activity_operations')).toEqual([]);
    expect(state.reads('space_activity_summary')).toEqual([]);
});

test('the single dialog keeps scoped generations and restores focus', async ({ page }) => {
    await signedIn(page);
    const result = await page.evaluate(async () => {
        const opener = document.createElement('button');
        opener.type = 'button';
        opener.textContent = 'Opener';
        document.getElementById('content').appendChild(opener);
        opener.focus();
        const focused = document.activeElement === opener;
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        showModal('First', '<p>first</p>', 'Confirm', async () => { await gate; return true; });
        document.getElementById('modalConfirmBtn').click();
        showModal('Second', '<p>second</p>');
        release();
        await new Promise(resolve => setTimeout(resolve, 0));
        const open = document.getElementById('adminModal').style.display;
        const title = document.getElementById('modalTitle').textContent;
        document.querySelector('#adminModal [data-action="close-modal"]').click();
        return { focused, open, title, focusRestored: document.activeElement === opener, dialogs: document.querySelectorAll('#adminModal').length };
    });
    expect(result).toEqual({ focused: true, open: 'flex', title: 'Second', focusRestored: true, dialogs: 1 });
});

test('logout disposes the dialog and every mount of the session', async ({ page }) => {
    await signedIn(page);
    await page.evaluate(() => { location.hash = '#/spaces/demo/consolidation'; });
    await expect.poll(() => routeMounts(page)).toEqual(['space-detail']);
    await page.evaluate(() => showModal('Pending', '<p>pending</p>', 'Confirm', () => new Promise(() => {})));
    await page.evaluate(() => document.getElementById('logoutBtn').click());
    await expect(page.locator('#loginOverlay')).not.toHaveClass(/hidden/);
    expect(await page.evaluate(() => HivemindLegacyHost.activeMounts().length)).toBe(0);
    expect(await page.locator('#adminModal').count()).toBe(0);
});

test('the root shell boots the legacy islands exactly once', async ({ page }) => {
    const state = await routePortal(page);
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    expect(await page.evaluate(() => HivemindLegacyHost.bootstrapOwner())).toBe('react-shell');
    await expect.poll(() => routeMounts(page)).toEqual(['dashboard']);
    expect(state.errors).toEqual([]);
});

// A host-mounted fragment on the real views (the later React Space frame).
async function mountIsland(page, view, params) {
    return page.evaluate(([fragmentView, fragmentParams]) => {
        const island = document.createElement('div');
        island.id = 'hostIsland';
        document.getElementById('content').appendChild(island);
        const identity = HivemindLegacyHost.beginRoute();
        window.__hostFragment = HivemindLegacyHost.mountFragment(island, { view: fragmentView, params: fragmentParams, ...identity });
        return !!window.__hostFragment;
    }, [view, params]);
}

// PR #1241 R1-F1/R2 (disposed Operator backup delete/restore) covered the legacy
// Backups fragment only: the React shell hands Backups to BackupsView
// (views-operator.js backupsView.external(); backups_1450), so they were removed (#1600).
test('a disposed Consolidation fragment releases its refresh registration (PR #1241 R1-F2)', async ({ page }) => {
    const state = await signedIn(page);
    await page.evaluate(() => PortalRefresh.configure({ enabled: true, intervalSeconds: 15 }));
    expect(await mountIsland(page, 'consolidation', { spaceId: 'demo', embedded: true })).toBe(true);
    await expect.poll(() => page.evaluate(() => PortalRefresh.state().available)).toBe(true);
    await page.evaluate(() => window.__hostFragment.dispose());
    expect(await page.evaluate(() => PortalRefresh.state().available)).toBe(false);
    const reads = state.reads('bank_consolidation_queues').length;
    await page.evaluate(() => PortalRefresh.refresh());
    await page.waitForTimeout(250);
    expect(state.reads('bank_consolidation_queues').length).toBe(reads);
    expect(state.errors).toEqual([]);
});
