// PUB-1 (#714) and PUB-3 (#1531): browser proof of the publication review and application pages.
//
// The pages are the production renderers (src/live_mem/auth/publication_page.py) fed with
// synthetic snapshots by fixtures/render_publication_pages.py; the browser receives them
// with the exact CSP the router sends and the real admin.css from disk. No server runs:
// every request is intercepted (as the other Portal specs do) and anything unexpected fails.
//
//   cd tests/e2e && HM_PYTHON=<repo>/.venv/bin/python ./node_modules/.bin/playwright test publication_714.spec.mjs
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { test, expect } from '@playwright/test';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const STATIC = path.join(ROOT, 'src/live_mem/static');
const ORIGIN = 'https://publication-714.e2e';
const VIEWPORTS = [
    { name: 'desktop-1440x900', width: 1440, height: 900, scale: 1 },
    { name: 'tablet-768x1024', width: 768, height: 1024, scale: 1 },
    { name: 'mobile-390x844', width: 390, height: 844, scale: 1 },
    { name: 'zoom200-720x450', width: 720, height: 450, scale: 2 },
];
const TYPES = { '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.png': 'image/png' };
const CONFIRM = 'Confirm this snapshot and destination';
// Page name -> the exact buttons the production renderer offers in that state.
const PAGES = {
    list: ['Review submissions'],
    empty: ['Review submissions'],
    draft: [CONFIRM, 'Withdraw'],
    confirmed: ['Submit to team-notes', 'Withdraw'],
    revised: ['Submit to team-notes', 'Withdraw'],
    submitted: ['Withdraw'],
    review: ['Approve this snapshot', 'Reject'],
    review_hostile: ['Approve this snapshot', 'Reject'],
    approved_review: ['Reject'],
    // #1531: application progress is shown as reported, with continue / recover where it applies.
    approved_waiting: ['Continue applying', 'Withdraw'],
    apply_refused: ['Continue applying', 'Withdraw'],
    applying: ['Continue applying'],
    completed: [],
    recovery_review: ['Recover and continue'],
    too_large: ['Withdraw'],
    withdrawn: [],
    refused: [],
    signed_out: [],
};

// The CI browser container has no project Python runtime (#1355): CI runs the same
// fixture on the host from the exact checkout and passes its JSON output here.
const rendered = JSON.parse(process.env.HM_PUBLICATION_PAGES
    ? fs.readFileSync(process.env.HM_PUBLICATION_PAGES, 'utf8')
    : execFileSync(process.env.HM_PYTHON || 'python3', ['tests/e2e/fixtures/render_publication_pages.py'], {
        cwd: ROOT, env: { ...process.env, PYTHONPATH: path.join(ROOT, 'src') }, maxBuffer: 32 * 1024 * 1024,
    }).toString());

async function open(page, name) {
    const unexpected = [];
    await page.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin === ORIGIN && url.pathname === `/proof/${name}`) {
            return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: rendered.pages[name],
                headers: { 'content-security-policy': rendered.csp, 'cache-control': 'no-store' } });
        }
        if (url.origin === ORIGIN && url.pathname.startsWith('/static/')) {
            const file = path.resolve(STATIC, url.pathname.slice('/static/'.length));
            if (file.startsWith(STATIC + path.sep) && fs.existsSync(file)) {
                return route.fulfill({ status: 200, contentType: TYPES[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file) });
            }
        }
        unexpected.push(url.href);
        return route.abort();
    });
    await page.addInitScript(() => {
        window.__csp = [];
        document.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective));
    });
    const response = await page.goto(`${ORIGIN}/proof/${name}`);
    expect(response.headers()['content-security-policy']).toBe(rendered.csp);
    return unexpected;
}

for (const viewport of VIEWPORTS) {
    test.describe(viewport.name, () => {
        test.use({ viewport: { width: viewport.width, height: viewport.height }, deviceScaleFactor: viewport.scale });

        for (const [name, buttons] of Object.entries(PAGES)) {
            test(`${name}: layout, targets, focus, inert content`, async ({ page }, info) => {
                const unexpected = await open(page, name);
                await page.emulateMedia({ reducedMotion: 'reduce' });
                await expect(page.locator('h1')).toHaveCount(1);
                await expect(page.locator('main')).toHaveCount(1);
                // The exact actions of this state, by accessible name and in source order.
                const offered = await page.getByRole('button').evaluateAll(list => list.map(b => b.textContent.trim()));
                expect(offered).toEqual(buttons);
                // No horizontal page overflow; the only scrolling regions are the content blocks and the table.
                const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
                expect(overflow, 'no horizontal page scroll').toBeLessThanOrEqual(0);
                // Every interactive target is at least 44x44 CSS px.
                const small = await page.evaluate(() => [...document.querySelectorAll('a, button, input:not([type=hidden]), textarea, select')]
                    .map(el => ({ el, r: el.getBoundingClientRect() })).filter(({ r }) => r.width > 0 && (r.width < 44 || r.height < 44))
                    .map(({ el, r }) => `${el.tagName} "${(el.textContent || el.name || '').trim().slice(0, 30)}" ${Math.round(r.width)}x${Math.round(r.height)}`));
                expect(small, 'targets under 44px').toEqual([]);
                // Content is data: nothing executed, nothing injected, no policy violation.
                expect(await page.evaluate(() => window.__hostile)).toBeUndefined();
                expect(await page.locator('main script, main img, main iframe, main [onerror], main a[href^="javascript"]').count()).toBe(0);
                expect(await page.evaluate(() => window.__csp)).toEqual([]);
                // Every form posts to this page family with the displayed snapshot binding and a CSRF value.
                for (const form of await page.locator('form').all()) {
                    const action = await form.getAttribute('action');
                    expect(action).toMatch(/^\/publications(\/[0-9a-f-]{36}\/(confirm|submit|cancel|approve|reject|apply)|\/review)$/);
                    if ((await form.getAttribute('method')) === 'post') {
                        const names = await form.locator('input[type=hidden]').evaluateAll(l => l.map(i => i.name).sort());
                        const bound = ['csrf', 'destination_space_id', 'payload_sha256', 'revision'];
                        // Only a manager's recover form adds the explicit recovery flag (#1531).
                        expect(names).toEqual(name === 'recovery_review' ? [...bound, 'recover'].sort() : bound);
                    }
                }
                // Keyboard: Tab reaches every control with a visible focus indicator, in document order.
                const count = await page.locator('a, button, input:not([type=hidden]), textarea, [tabindex="0"]').count();
                const order = [];
                for (let i = 0; i < count; i++) {
                    await page.keyboard.press('Tab');
                    order.push(await page.evaluate(() => {
                        const el = document.activeElement, s = getComputedStyle(el);
                        return { tag: el.tagName, ring: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0 };
                    }));
                }
                expect(order.filter(o => o.tag === 'BODY')).toEqual([]);
                expect(order.filter(o => !o.ring), 'focus indicator').toEqual([]);
                expect(unexpected, 'no request leaves the controlled harness').toEqual([]);
                const shot = info.outputPath(`${name}-${viewport.name}.png`);
                await page.screenshot({ path: shot, fullPage: true });
                await info.attach(`${name}-${viewport.name}`, { path: shot, contentType: 'image/png' });
            });
        }

        test('revised snapshot shows a text diff with non-color markers and a removed/added summary', async ({ page }) => {
            await open(page, 'review');
            await expect(page.getByText(/^changed since the previous revision$/)).toBeVisible();
            await expect(page.locator('.pub-line-add .pub-mark')).toHaveAttribute('aria-label', 'added');
            await expect(page.locator('.pub-line-del .pub-mark')).toHaveAttribute('aria-label', 'removed');
            await expect(page.locator('.pub-line-add')).toContainText('now clarified');
            await expect(page.getByText('Removed since the previous revision')).toBeVisible();
        });

        test('hostile text is shown as text and long identifiers wrap inside the viewport', async ({ page }) => {
            await open(page, 'review_hostile');
            await expect(page.locator('.pub-text').first()).toContainText('<script>window.__hostile');
            await expect(page.locator('.pub-text').first()).toContainText('onerror=');
            const widths = await page.locator('main .pub-item, main .pub-card').evaluateAll(l => l.map(e => e.scrollWidth - e.clientWidth));
            expect(Math.max(...widths)).toBeLessThanOrEqual(1);
            // A reviewer's page never shows a source path, bank file name or locator.
            const text = await page.locator('main').innerText();
            for (const secret of ['n9.md', 'progress.md', 'p_aaaa', 'locator', 'document_id']) expect(text).not.toContain(secret);
        });
    });
}
