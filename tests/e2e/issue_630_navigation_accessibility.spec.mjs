import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PORTAL_ENTRY, REACT_ENTRY } from './fixtures/portal-entry.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(HERE, '../../src/live_mem/static');
const ORIGIN = 'http://issue-630-navigation.e2e';
const CAPTURE_DIR_OVERRIDE = process.env.ISSUE_630_CAPTURE_DIR;

// #699 removed the "Live viewer" entry from operator navigation; /live stays
// reachable from the sign-in screen.
// #1459: the Dashboard entry is named Home and Analytics is the last primary
// entry of a settled session.
// #1740: legacy token administration is removed, so this token session has no Identity & Groups
// entry (a signed-in operator's is proven by admin_identity_routes_1682); the rollback shell keeps Access.
// #2118: Operations and Backups live in each space; Operator tools are for operator sessions only.
const NAV_NAMES = REACT_ENTRY ? [
    'Home', 'Spaces', 'Consolidation', 'Audit', 'Analytics',
    'Configuration', 'Maintenance',
] : [
    'Home', 'Spaces', 'Consolidation', 'Audit', 'Access', 'Analytics',
    'Configuration', 'Maintenance',
];
const OPERATOR_NAMES = new Set(['Configuration', 'Maintenance']);

const CONTENT_TYPE = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.woff2': 'font/woff2',
};

function json(route, body, status = 200) {
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

function serveStatic(route, relativePath) {
    const file = path.join(STATIC, relativePath);
    if (!file.startsWith(STATIC) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        return route.fulfill({ status: 404, body: 'not found' });
    }
    return route.fulfill({
        status: 200,
        contentType: CONTENT_TYPE[path.extname(file)] || 'application/octet-stream',
        body: fs.readFileSync(file),
    });
}

async function servePortal(page, { permissions = ['read', 'write', 'manage', 'admin'], meshAvailable = true } = {}) {
    await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        if (url.pathname === '/health') return json(route, { version: 'issue-630-test' });
        if (url.pathname === '/api/spaces') return json(route, { status: 'ok', spaces: [] });
        if (url.pathname === '/api/admin/mesh/availability') {
            return meshAvailable ? json(route, { status: 'ok' }) : route.fulfill({ status: 404, body: '' });
        }
        if (url.pathname === '/api/tool') {
            const { tool } = JSON.parse(route.request().postData() || '{}');
            if (tool === 'system_whoami') {
                return json(route, { status: 'ok', client_name: 'issue-630', auth_type: 'stored', permissions });
            }
            if (tool === 'space_list') return json(route, { status: 'ok', total: 0, spaces: [] });
            return json(route, { status: 'ok' });
        }
        if (url.pathname === '/' || url.pathname === '/') return serveStatic(route, PORTAL_ENTRY);
        if (url.pathname.startsWith('/static/')) return serveStatic(route, url.pathname.slice('/static/'.length));
        return route.fulfill({ status: 404, body: '' });
    });
}

async function expectNavigationNames(page, { mesh = true, operator = true } = {}) {
    // React pages may link a destination from their content too (the Home
    // attention banner's Configuration link): uniqueness is the navigation's.
    const nav = REACT_ENTRY ? page.locator('#sidebar') : page;
    const names = NAV_NAMES.filter(name => operator || !OPERATOR_NAMES.has(name));
    for (const name of names) {
        await expect(nav.getByRole('link', { name, exact: true })).toHaveCount(1);
    }
    const links = page.locator('#sidebar a');
    const observedNames = await observedSidebarLinkNames(page);
    // The React shell draws its brand link in the sidebar header, outside #sidebar.
    const expectedCount = names.length + (mesh ? 1 : 0) + (REACT_ENTRY ? 0 : 1); // brand link
    await expect(links).toHaveCount(expectedCount);
    expect(observedNames).toHaveLength(expectedCount);
    expect(observedNames.every(name => typeof name === 'string' && name.trim().length > 0),
        `every sidebar anchor has an accessible name: ${JSON.stringify(observedNames)}`).toBe(true);
    expect(new Set(observedNames).size, 'sidebar link names are unique').toBe(expectedCount);
    for (const name of observedNames) {
        await expect(nav.getByRole('link', { name, exact: true })).toHaveCount(1);
    }
    // The collapsed React rail shows the mark in place of its brand (#2288); every
    // displayed brand link is named and the hidden one is not exposed.
    if (REACT_ENTRY) await expect(page.getByRole('link', { name: 'hivemind', exact: true })).toHaveCount(await page.locator('a:is(.hm-shell-brand, .hm-shell-rail-brand):visible').count());
    else expect(observedNames).toContain('hivemind');
    expect(observedNames).not.toContain('Live viewer');
    await expect(page.locator('#sidebar a[href="/live"]')).toHaveCount(0);
    if (mesh) await expect(nav.getByRole('link', { name: 'Mesh', exact: true })).toHaveCount(1);
    else await expect(nav.getByRole('link', { name: 'Mesh', exact: true })).toHaveCount(0);
    return observedNames;
}

async function observedSidebarLinkNames(page) {
    const cdp = await page.context().newCDPSession(page);
    try {
        const { root } = await cdp.send('DOM.getDocument');
        const { nodeIds } = await cdp.send('DOM.querySelectorAll', { nodeId: root.nodeId, selector: '#sidebar a' });
        const names = [];
        for (const nodeId of nodeIds) {
            const { object } = await cdp.send('DOM.resolveNode', { nodeId });
            const { nodes } = await cdp.send('Accessibility.getPartialAXTree', { objectId: object.objectId, fetchRelatives: false });
            const link = nodes.find(node => node.role?.value === 'link');
            names.push(link?.name?.value ?? '');
        }
        return names;
    } finally {
        await cdp.detach();
    }
}

test('issue #630 names every shell navigation link and preserves keyboard, route, and permission behavior', async ({ page }, testInfo) => {
    const captureDir = CAPTURE_DIR_OVERRIDE || testInfo.outputPath('issue-630');
    fs.mkdirSync(captureDir, { recursive: true });
    await servePortal(page);

    const captures = [];
    for (const viewport of [
        { width: 1440, height: 900, label: '1440x900' },
        { width: 768, height: 1024, label: '768x1024' },
        { width: 390, height: 844, label: '390x844' },
    ]) {
        await page.setViewportSize(viewport);
        await page.goto(`${ORIGIN}/#/spaces`);
        // Below 768px the React shell renders its links only in the open drawer (read there).
        const drawerOnly = REACT_ENTRY && viewport.width < 768;
        if (!drawerOnly) await expect(page.locator('#sidebar a[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
        await page.screenshot({ path: path.join(captureDir, `after-${viewport.label}-rail.png`), fullPage: true });

        if (REACT_ENTRY && viewport.width <= 1023) {
            // React shell: a non-modal icon rail at tablet width, a modal drawer below 768px.
            const toggle = page.getByRole('button', { name: 'Menu', exact: true });
            const rail = () => page.locator('[data-slot="sidebar"]').evaluate(node => node.getBoundingClientRect().width);
            const drawer = page.getByRole('dialog', { name: 'Primary' });
            if (viewport.width >= 768) {
                await expect.poll(rail).toBeLessThan(100);
                await expectNavigationNames(page);
            } else await expect(page.locator('#sidebarNav')).toBeHidden();
            await expect(toggle).toHaveAttribute('aria-expanded', 'false');
            await toggle.focus();
            await page.keyboard.press('Enter');
            if (viewport.width >= 768) {
                await expect(toggle).toHaveAttribute('aria-expanded', 'true');
                await expect.poll(rail).toBeGreaterThan(200);
            } else {
                await expect(drawer).toBeVisible();
                expect(await drawer.evaluate(node => node.contains(document.activeElement))).toBe(true);
                await expect(page.locator('#sidebar a[data-nav="spaces"]')).toHaveAttribute('aria-current', 'page');
            }
            await expectNavigationNames(page);
            await page.screenshot({ path: path.join(captureDir, `after-${viewport.label}-menu-open.png`), fullPage: true });

            const spaces = page.getByRole('link', { name: 'Spaces', exact: true });
            for (let step = 0; step < 20 && !await spaces.evaluate(node => node === document.activeElement); step++) await page.keyboard.press('Tab');
            await expect(spaces).toBeFocused();
            await expect(spaces).toHaveCSS('outline-style', 'solid');

            const audit = page.getByRole('link', { name: 'Audit', exact: true });
            await audit.focus();
            await page.keyboard.press('Enter');
            await expect(page).toHaveURL(/#\/audit$/);
            await expect(page.locator('#content')).toBeFocused();
            if (viewport.width < 768) {
                // Navigation closes the modal drawer; the current link is read in the reopened one.
                await expect(drawer).toBeHidden();
                await expect(toggle).toHaveAttribute('aria-expanded', 'false');
                await toggle.click();
                await expect(page.locator('#sidebar a[data-nav="audit"]')).toHaveAttribute('aria-current', 'page');
                await page.keyboard.press('Escape');
                await expect(drawer).toBeHidden();
            } else await expect(page.locator('#sidebar a[data-nav="audit"]')).toHaveAttribute('aria-current', 'page');
        } else if (viewport.width <= 1023) {
            await expect(page.locator('#sidebar .nav-label').first()).toHaveCSS('display', 'none');
            // #781: below 768px the closed menu band exposes only the menu button.
            if (viewport.width >= 768) await expectNavigationNames(page);
            else await expect(page.locator('#sidebarNav')).toBeHidden();
            const toggle = page.getByRole('button', { name: 'Menu', exact: true });
            await expect(toggle).toHaveAttribute('aria-expanded', 'false');
            await toggle.focus();
            await page.keyboard.press('Enter');
            await expect(page.locator('#sidebar')).toHaveClass(/sidebar--drawer-open/);
            await expect(page.locator('#sidebar a.nav-item').first()).toBeFocused();
            await expect(page.locator('#sidebar .nav-label').first()).toHaveCSS('display', 'block');
            await expectNavigationNames(page);
            await page.screenshot({ path: path.join(captureDir, `after-${viewport.label}-menu-open.png`), fullPage: true });

            await page.keyboard.press('Tab');
            const spaces = page.getByRole('link', { name: 'Spaces', exact: true });
            await expect(spaces).toBeFocused();
            await expect(spaces).toHaveCSS('outline-style', 'solid');

            const audit = page.getByRole('link', { name: 'Audit', exact: true });
            await audit.focus();
            await page.keyboard.press('Enter');
            await expect(page).toHaveURL(/#\/audit$/);
            await expect(page.locator('#sidebar a[data-nav="audit"]')).toHaveAttribute('aria-current', 'page');
            await expect(toggle).toHaveAttribute('aria-expanded', 'false');
            await expect(page.locator('#content')).toBeFocused();
        } else {
            await expectNavigationNames(page);
            await page.goto(`${ORIGIN}/#/dashboard`);
            await expect(page).toHaveURL(/#\/dashboard$/);
            await expectNavigationNames(page);
            const spaces = page.getByRole('link', { name: 'Spaces', exact: true });
            await spaces.focus();
            await expect(spaces).toBeFocused();
            await page.keyboard.press('Enter');
            await expect(page).toHaveURL(/#\/spaces$/);
            await expect(spaces).toHaveAttribute('aria-current', 'page');
        }

        captures.push({ viewport: viewport.label, route: new URL(page.url()).hash, names: await observedSidebarLinkNames(page), mesh: true });
    }

    // 720×450 CSS pixels verifies the reflow expected at 200% of 1440×900; it does not change native browser zoom.
    await page.setViewportSize({ width: 720, height: 450 });
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('#sidebarNav')).toBeHidden(); // #781 menu band below 768px
    await page.getByRole('button', { name: 'Menu', exact: true }).click();
    await expectNavigationNames(page);
    await page.screenshot({ path: path.join(captureDir, 'reflow-200-percent-equivalent-720x450.png'), fullPage: true });
    captures.push({ viewport: '200% (720x450 CSS px)', route: new URL(page.url()).hash, names: await observedSidebarLinkNames(page), mesh: true });

    // The existing capability-gated Mesh link stays absent for non-admin identities.
    const nonAdminPage = await page.context().newPage();
    await servePortal(nonAdminPage, { permissions: ['read', 'write'], meshAvailable: false });
    await nonAdminPage.setViewportSize({ width: 390, height: 844 });
    await nonAdminPage.goto(`${ORIGIN}/#/spaces`);
    await nonAdminPage.getByRole('button', { name: 'Menu', exact: true }).click(); // #781 menu band
    // #2118: a write session is not an operator: no Operator tools, on a phone too.
    await expectNavigationNames(nonAdminPage, { mesh: false, operator: false });
    for (const name of ['configuration', 'operations', 'backups', 'maintenance']) await expect(nonAdminPage.locator(`#sidebar a[data-nav="${name}"]`)).toHaveCount(0);
    await nonAdminPage.close();

    fs.writeFileSync(path.join(captureDir, 'accessible-navigation.json'), `${JSON.stringify(captures, null, 2)}\n`);
});
