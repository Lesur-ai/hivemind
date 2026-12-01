import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { serveSpace, mountSpaceBase, ORIGIN, RENDERINGS, spaceContrast, HOSTILE } from './fixtures/space-frame-781.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';

// #1519 SV-RECOVERY: the production recovery module through the existing
// non-public #1510 composition fixture (real shell, host mount, transport).
test.skip(!REACT_ENTRY, 'The new composition belongs to the existing React bootstrap');

const FULL = suffix => `billing-api/full-${suffix.repeat(32)}`;
const rows = () => [
    { backup_id: FULL('d'), space_id: 'billing-api', timestamp: '2026-10-31T08:40:00Z', state: 'draining', coverage: 'SHORT/MID/LONG', description: 'Before tax migration' },
    { backup_id: FULL('a'), space_id: 'billing-api', timestamp: '2026-10-30T09:00:00Z', state: 'complete', coverage: 'SHORT/MID/LONG', size: 4404019, description: 'Created from the Space page' },
    { backup_id: FULL('f'), space_id: 'billing-api', timestamp: '2026-10-29T18:00:00Z', state: 'failed', coverage: 'SHORT/MID/LONG', description: HOSTILE },
    { backup_id: 'billing-api/2026-10-28T10-00-00', space_id: 'billing-api', timestamp: '2026-10-28T10-00-00', total_size: 182000, description: 'Before rules change' },
];
async function open(page, options = {}) {
    const state = await serveSpace(page, { backups: rows(), ...options });
    await page.addInitScript(() => {
        window.__alerts = []; window.alert = message => window.__alerts.push(String(message));
        window.__revoked = []; window.__toasts = [];
        const revoke = URL.revokeObjectURL.bind(URL);
        URL.revokeObjectURL = url => { window.__revoked.push(url); revoke(url); };
    });
    await page.goto(`${ORIGIN}/#/dashboard`);
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('html')).toHaveAttribute('data-hm-bootstrap', 'react-shell');
    await page.evaluate(() => { const show = window.showToast; window.showToast = (kind, text) => { window.__toasts.push([kind, text]); return show?.(kind, text); }; });
    expect(await mountSpaceBase(page, { modules: options.modules || ['recovery'], tab: options.tab || 'settings' })).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    return state;
}
// Full-page stitching misplaces the sticky top bar, the 100vh navigation and
// fixed overlays. Pages are captured in a viewport grown to their height;
// open overlays in the real viewport.
async function capture(page, info, name, { viewport = false } = {}) {
    await page.evaluate(() => document.fonts.ready);
    // Overlays fade in: capture their settled state, never a transition frame.
    await page.waitForFunction(() => document.getAnimations().every(animation => animation.playState !== 'running' || animation.effect?.getTiming().iterations === Infinity));
    const file = info.outputPath(`${name}.png`);
    const size = page.viewportSize();
    if (!viewport && !(await page.getByRole('dialog').count())) {
        const height = await page.evaluate(() => Math.ceil(document.documentElement.scrollHeight));
        if (height > size.height) await page.setViewportSize({ width: size.width, height });
    }
    await page.screenshot({ path: file });
    if (page.viewportSize().height !== size.height) await page.setViewportSize(size);
    if (process.env.HIVEMIND_QA1519_DIR) {
        fs.mkdirSync(process.env.HIVEMIND_QA1519_DIR, { recursive: true });
        fs.copyFileSync(file, path.join(process.env.HIVEMIND_QA1519_DIR, `${name}.png`));
    }
    await info.attach(name, { path: file, contentType: 'image/png' });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}
const recovery = page => page.locator('[data-space-recovery]');
const dialog = page => page.getByRole('dialog');
// #2118: the list of backups opens in a drawer from the Settings card.
const LIST = 'Backups of billing-api';
const listed = page => page.getByRole('dialog', { name: LIST });
const listRows = page => listed(page).locator('tbody tr');
async function openList(page) {
    await recovery(page).getByRole('button', { name: 'View backups', exact: true }).click();
    await expect(listed(page).getByRole('table', { name: LIST })).toBeVisible();
    return listed(page);
}
const action = (page, title) => page.getByRole('dialog', { name: title });
const calls = (state, tool) => state.calls.filter(call => call.tool === tool);

const personalSettings = rights => ({
    modules: ['settings'], permissions: rights, browserOwnerBackups: true,
    responses: { system_whoami: { status: 'ok', client_name: 'owner@example.org',
        auth_type: 'auth17', auth_mode: 'browser', user_id: 'personal-owner',
        permissions: rights, allowed_spaces: ['billing-api'] } },
});
const personalInfo = rights => args => ({ status: 'ok', space_id: args.space_id, kind: 'personal',
    session_actions: rights, description: 'Personal memory', hive_status_label: 'local_only' });

test('personal owner creates and downloads a SHORT and MID copy', async ({ page }, info) => {
    const backupId = 'billing-api/2026-11-20T10-00-00';
    let backups = [];
    const rights = ['read', 'write', 'manage'];
    const state = await open(page, { ...personalSettings(rights),
        handlers: {
            space_info: personalInfo(rights),
            backup_list: () => ({ status: 'ok', backups }),
            backup_create: args => {
                expect(args).toMatchObject({ space_id: 'billing-api', complete: false, description: 'Before maintenance' });
                backups = [{ backup_id: backupId, space_id: 'billing-api', kind: 'personal', state: 'legacy',
                    timestamp: '2026-11-20T10:00:00Z', coverage: 'SHORT/MID', description: args.description,
                    browser_actions: { download: true, delete: false, restore: false } }];
                return { status: 'created', backup_id: backupId, coverage: 'SHORT/MID' };
            },
        },
    });
    const card = recovery(page);
    await expect(card).toContainText('No backup yet.');
    await expect(card).not.toContainText("Couldn't load backups");
    await card.getByRole('button', { name: 'Create backup', exact: true }).click();
    const create = action(page, 'Create a personal backup');
    await expect(create).toContainText('SHORT and MID only');
    await expect(create).not.toContainText('Writes pause during capture');
    await capture(page, info, '2804-personal-create', { viewport: true });
    await create.getByRole('textbox', { name: 'Description (optional)' }).fill('Before maintenance');
    await create.getByRole('button', { name: 'Create backup', exact: true }).press('Enter');
    await expect(create).toContainText('Personal backup created');
    await expect(create.locator('.hm-space-recovery-outcome')).toBeFocused();
    await create.getByRole('button', { name: 'Close', exact: true }).last().press('Enter');
    await expect(card.getByRole('button', { name: 'Create backup', exact: true })).toBeFocused();
    const list = await openList(page);
    await expect(list).toContainText('Personal copy');
    await expect(list.getByRole('button', { name: /^Delete backup/ })).toHaveCount(0);
    await expect(card.locator('[data-danger-action]')).toHaveCount(0);
    const saved = page.waitForEvent('download');
    await list.getByRole('button', { name: /^Download backup of / }).click();
    expect((await saved).suggestedFilename()).toBe('billing-api-backup.tar.gz');
    expect(state.archives).toEqual([backupId]);
    const detailsButton = list.getByRole('button', { name: /^Details of backup/ });
    await detailsButton.press('Enter');
    const details = action(page, 'Backup details');
    await expect(details).toContainText('SHORT · MID');
    await expect(details).toContainText('LONG documents are outside this copy');
    await expect(details.getByText('Restoration', { exact: true })).toHaveCount(0);
    await expect(details.locator('[tabindex="-1"]:has(> .hm-backups-detail)')).toBeFocused();
    await capture(page, info, '2804-personal-details', { viewport: true });
    await details.getByRole('button', { name: 'Back to backups' }).press('Enter');
    await expect(detailsButton).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(card.getByRole('button', { name: 'View backups' })).toBeFocused();
});

test('read-only personal owner lists and downloads a copy', async ({ page }) => {
    const rights = ['read'];
    const backupId = 'billing-api/2026-11-20T10-00-00';
    const state = await open(page, { ...personalSettings(rights), handlers: { space_info: personalInfo(rights) },
        backups: [{ backup_id: backupId, kind: 'personal', state: 'legacy',
            timestamp: '2026-11-20T10:00:00Z', coverage: 'SHORT/MID', browser_actions: { download: true } }],
    });
    await expect(recovery(page).getByRole('button', { name: 'Create backup', exact: true })).toHaveCount(0);
    const list = await openList(page);
    const saved = page.waitForEvent('download');
    await list.getByRole('button', { name: /^Download backup of / }).click();
    expect((await saved).suggestedFilename()).toBe('billing-api-backup.tar.gz');
    expect(state.archives).toEqual([backupId]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
    test(`recovery module ${rendering.name} ${theme}`, async ({ page }, info) => {
        await page.setViewportSize(rendering);
        await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
        const state = await open(page);
        const card = recovery(page);
        await expect(card.getByRole('heading', { level: 2, name: 'Backups' })).toBeVisible();
        await expect(card.locator('[data-backup-summary]')).toContainText('4 backups');
        await expect(card.getByRole('table')).toHaveCount(0);
        await expect(card.getByRole('heading', { level: 2, name: 'Danger zone' })).toBeVisible();
        await expect(card.locator('[data-danger-action]')).toHaveCount(2);
        const list = await openList(page);
        const table = list.getByRole('table', { name: LIST });
        await expect(table.locator('tbody tr')).toHaveCount(4);
        await expect(table.locator('tbody [data-slot="lozenge"]')).toHaveText(['Waiting for accepted writes', 'Verified', 'Failed', 'Not verified']);
        await expect(table).toContainText(HOSTILE);
        expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
        await expect(list.getByRole('button', { name: /^Restore/ })).toHaveCount(0);
        const downloads = list.getByRole('button', { name: /^Download backup of / });
        expect(await downloads.evaluateAll(nodes => nodes.map(node => node.disabled))).toEqual([true, false, true, false]);
        expect(await list.getByRole('button', { name: /^Delete backup of / }).evaluateAll(nodes => nodes.map(node => node.disabled))).toEqual([true, false, false, false]);
        expect(await smallTouchTargets(page, '[data-slot="drawer-popup"] button')).toEqual([]);
        await capture(page, info, `1519-${rendering.name}-${theme}-list`);
        await compareDashboardDesignSystem(page, `1519-${rendering.name}-${theme}-list`, null,
            { scope: '[data-base-ui-portal] .hm-coss', minimum: 3, screen: 'space', outputDir: process.env.HIVEMIND_QA1519_DIR });
        await page.keyboard.press('Escape');
        await expect(listed(page)).toHaveCount(0);
        expect(await smallTouchTargets(page, '[data-space-recovery] button')).toEqual([]);
        expect((await spaceContrast(page, '[data-space-recovery]')).failures).toEqual([]);
        await capture(page, info, `1519-${rendering.name}-${theme}`);
        await compareDashboardDesignSystem(page, `1519-${rendering.name}-${theme}`, null,
            { scope: '[data-space-recovery] .hm-coss', minimum: 4, screen: 'space', outputDir: process.env.HIVEMIND_QA1519_DIR });
        await card.getByRole('button', { name: 'Delete space', exact: true }).click();
        await expect(dialog(page)).toBeVisible();
        await expect(dialog(page).getByRole('button', { name: 'Delete space', exact: true })).toBeDisabled();
        await capture(page, info, `1519-${rendering.name}-${theme}-delete-dialog`);
        await compareDashboardDesignSystem(page, `1519-${rendering.name}-${theme}-dialog`, null,
            { scope: '[data-base-ui-portal] .hm-coss', minimum: 3, screen: 'space', outputDir: process.env.HIVEMIND_QA1519_DIR });
        await page.keyboard.press('Escape');
        await expect(dialog(page)).toHaveCount(0);
        await expect(card.getByRole('button', { name: 'Delete space', exact: true })).toBeFocused();
        expect(calls(state, 'space_delete')).toEqual([]);
        expect(state.errors).toEqual([]); expect(state.unexpected).toEqual([]);
    });
}

test('lazy Settings read, loading, error, stale, empty and read-only presentation', async ({ page }, info) => {
    const state = await open(page, { tab: 'overview' });
    expect(calls(state, 'backup_list')).toEqual([]);
    const release = state.hold('backup_list');
    await page.locator('[data-space-base]').getByRole('tab', { name: 'Settings', exact: true }).click();
    await expect(recovery(page)).toContainText('Loading backups…');
    await capture(page, info, '1519-loading');
    release();
    await expect(recovery(page).locator('[data-backup-summary]')).toContainText('4 backups');
    expect(calls(state, 'backup_list')).toEqual([{ tool: 'backup_list', arguments: { space_id: 'billing-api' } }]);
    state.responses = { backup_list: { status: 'error', message: 'Backend unavailable' } };
    await page.locator('#portalRefresh').click();
    await expect(recovery(page)).toContainText('Showing the last known list');
    await expect(recovery(page).locator('[data-backup-summary]')).toContainText('4 backups');
    await capture(page, info, '1519-stale');
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    await expect(recovery(page)).toContainText("Couldn't load backups");
    await expect(recovery(page)).not.toContainText('No backup yet');
    await capture(page, info, '1519-error');
    state.responses = {}; state.backups = [];
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    await expect(recovery(page)).toContainText('No backup yet.');
    await capture(page, info, '1519-empty');
    state.backups = rows(); state.permissions = ['read'];
    await page.evaluate(() => showLogin());
    // #3123: the next session starts on reload, not from a token typed in the card.
    await page.reload();
    await expect(page.locator('#loginOverlay')).toHaveCSS('opacity', '0');
    await expect(page.locator('#dashPage')).toBeVisible();
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    // The server's read-only allowlist refuses backup_list: honest unavailability, no controls.
    await expect(recovery(page)).toContainText('Backups unavailable');
    await expect(recovery(page)).not.toContainText('No backup yet');
    await expect(recovery(page).getByRole('button')).toHaveCount(0);
    await expect(recovery(page).getByRole('heading', { name: 'Danger zone' })).toHaveCount(0);
    await capture(page, info, '1519-read-only');
    expect(state.refusals.map(call => call.tool)).toEqual(['backup_list']);
    expect(state.errors).toEqual([]);
});

// #2118 R1 (PD decision): a backup is restored only into an absent space, from Create space.
// The danger zone of a live space explains that path and sends nothing.
test('the danger zone explains how a backup is restored and offers no restore of a live space', async ({ page }, info) => {
    const state = await open(page);
    const danger = recovery(page).locator('[data-danger-action="restore"]');
    await expect(danger).toContainText('A backup is never restored over an existing space.');
    await expect(danger).toContainText('Delete this space, then restore it with Spaces › Create space › A backup of a deleted space');
    await expect(danger).toContainText('Create space › A complete archive');
    await expect(danger.getByRole('button')).toHaveCount(0);
    await expect(danger.getByRole('link')).toHaveCount(0);
    await expect(recovery(page).locator('[data-danger-action="space"]').getByRole('button', { name: 'Delete space', exact: true })).toBeVisible();
    await capture(page, info, '1519-restore-explained');
    expect(calls(state, 'backup_restore')).toEqual([]);
    expect(state.errors).toEqual([]);
});

test('space deletion: unknown result never retries or navigates; partial stays; only confirmed deletion leaves', async ({ page }, info) => {
    const state = await open(page);
    await page.route('**/api/tool', route => route.request().postDataJSON().tool === 'space_delete' ? route.abort('failed') : route.fallback());
    const start = page.url();
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect(dialog(page).getByRole('alert')).toContainText('Space deletion outcome unknown');
    await expect(dialog(page).getByRole('button', { name: 'Delete space', exact: true })).toHaveCount(0);
    await capture(page, info, '1519-delete-unknown');
    expect(page.url()).toBe(start);
    await page.unroute('**/api/tool');
    await dialog(page).getByRole('button', { name: 'Close', exact: true }).last().click();
    await expect(page.locator('[data-recovery-receipt="unknown"]')).toContainText('Space deletion outcome unknown');
    await page.locator('[data-recovery-receipt]').getByRole('button', { name: 'Dismiss deletion receipt' }).click();
    expect(calls(state, 'space_delete')).toEqual([]);
    state.responses = { space_delete: { status: 'partial', space_id: 'billing-api', recovery_required: true, message: 'Payload deletion could not be confirmed.',
        files_total: 7, files_deleted: 3, failed_keys: ['billing-api/live/a.md', HOSTILE], access_grants_pending: 2, recovery: { retry_safe: false, action: 'Inspect the listed keys.' } } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect(dialog(page).locator('[data-recovery-required="true"]')).toContainText('Deletion incomplete · recovery required');
    await expect(dialog(page)).toContainText('Files deleted: 3 of 7');
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    await capture(page, info, '1519-delete-partial', { viewport: true });
    expect(page.url()).toBe(start);
    // R1-F1: the payload is gone, so the space metadata is too. The refreshed
    // frame hides Settings; the mount-bound receipt keeps the instructions.
    // The automatic refresh may land while the dialog is still open.
    state.responses.space_info = { status: 'not_found', message: "Space 'billing-api' not found" };
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(recovery(page)).toHaveCount(0);
    await expect(dialog(page)).toHaveCount(0);
    const receipt = page.locator('[data-recovery-receipt="partial"]');
    await expect(receipt).toContainText('Deletion incomplete · recovery required');
    await expect(receipt).toContainText('Recovery action: Inspect the listed keys.');
    await expect(receipt).toContainText('Files deleted: 3 of 7. Access grants pending: 2.');
    await page.locator('#portalRefresh').click();
    await expect(receipt).toContainText('billing-api/live/a.md');
    await capture(page, info, '1519-delete-partial-receipt');
    expect(page.url()).toBe(start);
    await receipt.getByRole('button', { name: 'Dismiss deletion receipt' }).click();
    await expect(receipt).toHaveCount(0);
    delete state.responses.space_info;
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    await expect(page.locator('[data-recovery-receipt]')).toHaveCount(0);
    state.responses = { space_delete: { status: 'grants_cleaned', access_grants_removed: 2 } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect(dialog(page)).toContainText('the space was not deleted');
    expect(page.url()).toBe(start);
    await dialog(page).getByRole('button', { name: 'Close', exact: true }).last().click();
    state.responses = { space_delete: { status: 'deleted', files_deleted: 12, access_grants_removed: 1 } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect(page).toHaveURL(/#\/spaces$/);
    expect(await page.evaluate(() => window.__toasts)).toEqual([['ok', 'Space billing-api deleted (12 files, 1 access grants removed).']]);
    expect(calls(state, 'space_delete').map(call => call.arguments)).toEqual(Array(3).fill({ space_id: 'billing-api', confirm: true }));
    expect(await page.evaluate(() => window.__alerts)).toEqual([]);
    expect(state.errors).toEqual([]);
});

test('a refresh that removes Settings before the deletion answer still keeps the receipt (both orderings)', async ({ page }, info) => {
    const state = await open(page);
    // Partial answer released after the frame has already lost the space metadata.
    const release = state.hold('space_delete');
    state.responses = { space_delete: { status: 'partial', recovery_required: true, message: 'Access grant cleanup could not be confirmed.',
        files_total: 5, files_deleted: 5, failed_keys: [], access_grants_pending: 1, recovery: { retry_safe: true, action: 'Retry with recover_access_grants=True after inspection.' } } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect.poll(() => calls(state, 'space_delete').length).toBe(1);
    state.responses.space_info = { status: 'not_found', message: "Space 'billing-api' not found" };
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(recovery(page)).toHaveCount(0);
    release();
    const receipt = page.locator('[data-recovery-receipt="partial"]');
    await expect(receipt).toContainText('Deletion incomplete · recovery required');
    await expect(receipt).toContainText('Recovery action: Retry with recover_access_grants=True after inspection.');
    await capture(page, info, '1519-delete-partial-late-receipt');
    await receipt.getByRole('button', { name: 'Dismiss deletion receipt' }).click();
    // Lost answer released after the same metadata loss.
    state.responses = {};
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    let held = null;
    await page.route('**/api/tool', route => { if (route.request().postDataJSON().tool === 'space_delete') held = route; else return route.fallback(); });
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect.poll(() => held !== null).toBe(true);
    state.responses.space_info = { status: 'not_found', message: "Space 'billing-api' not found" };
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    await expect(recovery(page)).toHaveCount(0);
    await held.abort('failed');
    await expect(page.locator('[data-recovery-receipt="unknown"]')).toContainText('Space deletion outcome unknown');
    await page.unroute('**/api/tool');
    expect(page.url()).toMatch(/#\/dashboard$/);
    await page.locator('[data-recovery-receipt]').getByRole('button', { name: 'Dismiss deletion receipt' }).click();
    // R3: metadata lost, then a tab change before the answer. The tab change
    // aborts the request on the same mount: the outcome is unknown, kept.
    state.responses = {};
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    const tabbed = state.hold('space_delete');
    state.responses = { space_delete: { status: 'partial', recovery_required: true, message: 'Payload deletion could not be confirmed.' } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect.poll(() => calls(state, 'space_delete').length).toBe(2);
    state.responses.space_info = { status: 'not_found', message: "Space 'billing-api' not found" };
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    await expect(recovery(page)).toHaveCount(0);
    await page.locator('[data-space-base]').getByRole('tab', { name: 'Activity', exact: true }).click();
    await expect(page.locator('[data-recovery-receipt="unknown"]')).toContainText('Space deletion outcome unknown');
    tabbed();
    await expect(page.locator('[data-recovery-receipt="unknown"]')).toBeVisible();
    expect(page.url()).toMatch(/#\/dashboard$/);
    // Confirmed answer after the same metadata loss: still leaves, once.
    state.responses = {};
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    const confirm = state.hold('space_delete');
    state.responses = { space_delete: { status: 'deleted', files_deleted: 9, access_grants_removed: 2 } };
    await recovery(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog(page).getByLabel('Type billing-api to confirm').fill('billing-api');
    await dialog(page).getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect.poll(() => calls(state, 'space_delete').length).toBe(3);
    state.responses.space_info = { status: 'not_found', message: "Space 'billing-api' not found" };
    await page.evaluate(() => window.__spaceBaseController.refresh({ automatic: true }).catch(() => {}));
    await expect(recovery(page)).toHaveCount(0);
    confirm();
    await expect(page).toHaveURL(/#\/spaces$/);
    expect(await page.evaluate(() => window.__toasts)).toEqual([['ok', 'Space billing-api deleted (9 files, 2 access grants removed).']]);
    expect(state.errors).toEqual([]);
});

test('target switch discards the dialog; duplicate submits send one request; backup deletion refreshes', async ({ page }) => {
    const state = await open(page);
    await (await openList(page)).getByRole('button', { name: /^Delete backup of / }).nth(1).click();
    await action(page, 'Delete this backup').getByLabel('Type billing-api to confirm').fill('billing-api');
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings', spaceId: 'second-space' })).toBe(true);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-space-base', 'second-space');
    await expect(dialog(page)).toHaveCount(0);
    expect(calls(state, 'backup_delete')).toEqual([]);
    expect(await mountSpaceBase(page, { modules: ['recovery'], tab: 'settings' })).toBe(true);
    await expect(recovery(page).locator('[data-backup-summary]')).toContainText('4 backups');
    const release = state.hold('backup_delete');
    await (await openList(page)).getByRole('button', { name: /^Delete backup of / }).nth(1).click();
    const box = action(page, 'Delete this backup');
    await box.getByLabel('Type billing-api to confirm').fill('billing-api');
    const confirm = box.getByRole('button', { name: 'Delete backup', exact: true });
    await confirm.click();
    await expect(box.getByRole('button', { name: 'Working…' })).toBeDisabled();
    await box.getByRole('button', { name: 'Working…' }).dispatchEvent('click');
    await page.keyboard.press('Escape');
    await expect(box).toBeVisible();
    await expect(page.locator('[data-slot="drawer-popup"]')).toHaveAttribute('data-open', '');
    const listed = calls(state, 'backup_list').length;
    state.backups = rows().filter(row => row.backup_id !== FULL('a'));
    state.responses = { backup_delete: { status: 'deleted', files_deleted: 1 } };
    release();
    await expect(box).toContainText('Backup deleted. Space data is unchanged.');
    expect(calls(state, 'backup_delete').map(call => call.arguments)).toEqual([{ confirm: true, backup_id: FULL('a') }]);
    // The outcome stays in its dialog; closing it returns to the refreshed list in the drawer.
    await box.getByRole('button', { name: 'Close', exact: true }).first().click();
    await expect(box).toHaveCount(0);
    await expect(listRows(page)).toHaveCount(3);
    expect(calls(state, 'backup_list').length).toBe(listed + 1);
    expect(state.errors).toEqual([]);
});

test('download streams through the archive funnel and reports failures without alert', async ({ page }, info) => {
    const state = await open(page);
    const list = await openList(page);
    const saved = page.waitForEvent('download');
    await list.getByRole('button', { name: /^Download backup of / }).nth(1).click();
    const file = await saved;
    expect(file.suggestedFilename()).toBe('billing-api-backup.tar.gz');
    await expect(list.getByRole('status')).toContainText('Download requested');
    expect(await page.evaluate(() => window.__revoked.length)).toBe(0);
    expect(state.archives).toEqual([FULL('a')]);
    state.archive = { status: 403, body: { status: 'error', message: 'Archive download requires manage permission.' } };
    await list.getByRole('button', { name: /^Download backup of / }).nth(3).click();
    await expect(list.getByRole('alert')).toContainText('Download failed');
    await expect(list.getByRole('alert')).toContainText('Archive download requires manage permission. Nothing was saved.');
    await capture(page, info, '1519-download-failed');
    expect(await page.evaluate(() => window.__alerts)).toEqual([]);
    expect(state.archives).toEqual([FULL('a'), 'billing-api/2026-10-28T10-00-00']);
    await page.keyboard.press('Escape');
    await expect(listed(page)).toHaveCount(0);
    // Creation goes through the existing complete-capture service.
    state.responses = { backup_create: { status: 'accepted', backup_id: FULL('e') } };
    await recovery(page).getByRole('button', { name: 'Create backup', exact: true }).click();
    await expect(dialog(page)).not.toContainText('Maximum 64 MiB');
    await expect(dialog(page)).toContainText('Temporary disk capacity is required');
    await capture(page, info, '1586-complete-confirmation');
    await dialog(page).getByLabel('Description (optional)').fill('Before invoice export');
    await dialog(page).getByRole('button', { name: 'Create backup', exact: true }).click();
    await expect(dialog(page)).toContainText('Backup accepted');
    expect(calls(state, 'backup_create').map(call => call.arguments)).toEqual([{ description: 'Before invoice export', complete: true, space_id: 'billing-api' }]);
    expect(state.errors).toEqual([]);
});
