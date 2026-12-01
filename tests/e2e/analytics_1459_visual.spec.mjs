// Source-bound browser evidence: the real React production bundle and the
// backend-generated #698 fixtures, never a production measurement.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { serveStatic } from './fixtures/analytics-harness.mjs';
import { open, noOverflow } from './fixtures/operations-1458.mjs';
import { REACT_ENTRY, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { payloads } from './fixtures/dashboard-698.mjs';

serveStatic(test);
const capture = process.env.HIVEMIND_1459_CAPTURE_DIR;
const image = async (page, name) => {
    if (capture) { fs.mkdirSync(capture, { recursive: true }); await page.screenshot({ path: path.join(capture, name), fullPage: true }); }
};

for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) for (const theme of ['light', 'dark']) {
    test(`1459 production Analytics ${width}x${height} ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width, height });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        const state = await open(page, { hash: '#/analytics' });
        await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
        await expect(page.locator('[data-panel^="analytics-"]')).toHaveCount(10);
        await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
        expect(await noOverflow(page)).toBe(true);
        expect(await smallTouchTargets(page, '#dashPage button, #dashPage [role="combobox"]', { chrome: true })).toEqual([]);
        if (width === 1440) {
            const daily = page.locator('[data-panel="analytics-tokens"] .hm-analytics-daily-scroll');
            expect(await daily.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            expect(await daily.locator('.hm-analytics-day').evaluateAll(nodes => nodes.every(el => el.scrollWidth <= el.clientWidth + 1))).toBe(true);
        }
        expect(state.tool('space_activity_summary').length).toBe(1);
        expect(state.tool('space_activity_operations').length).toBe(0);
        await image(page, `analytics-${width}-${theme}.png`);
        await page.locator('[data-panel="analytics-durations"]').getByText('Details', { exact: true }).first().click();
        await expect(page.locator('#dashDurations')).toBeVisible();
        expect(await noOverflow(page)).toBe(true);
        await image(page, `details-${width}-${theme}.png`);
    });
}

for (const theme of ['light', 'dark']) {
    test(`1459 unavailable and partial states ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        const state = await open(page, { hash: '#/analytics', summary: () => ({ status: 'unavailable', reason: 'index_warming' }) });
        await expect(page.locator('#dashNotice')).toContainText('warming up');
        await image(page, `unavailable-${theme}.png`);
        state.summary = args => {
            const data = structuredClone(state.P[`summary_executed_${args.window}`]);
            data.compaction = null;
            data.status = 'partial';
            data.errors = [{ section: 'compaction', code: 'section_failed' }];
            data.families.consolidation.notes_processed = { sum: 0, reported: 1, of: 3 };
            data.kpis.notes_received.processed = 0;
            return data;
        };
        await page.locator('#dashNotice').getByRole('button', { name: 'Retry' }).click();
        await expect(page.locator('[data-panel="analytics-compaction"]')).toContainText('section_failed');
        await expect(page.locator('[data-panel="analytics-long"]')).toBeVisible();
        await image(page, `partial-${theme}.png`);
    });
    test(`1459 loading, error and local permission states ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        const state = await open(page, { hash: '#/analytics', summary: () => gate });
        await expect(page.locator('#dashNotice')).toContainText('Loading');
        await image(page, `loading-${theme}.png`);
        release({ status: 'error', code: 'internal', message: 'Synthetic read failure.' });
        await expect(page.locator('#dashNotice')).toContainText('Synthetic read failure.');
        await image(page, `error-${theme}.png`);
        expect(state.tool('space_activity_operations')).toHaveLength(0);
        await page.close();
    });
    test(`1459 local scoped analytics ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        const state = await open(page, { hash: '#/analytics', local: true, permissions: ['read'] });
        await expect(page.locator('#dashKpis .dash-kpi')).toHaveCount(6);
        await expect(page.locator('#dashPage')).not.toContainText('Graph volumes');
        expect(state.tool('space_activity_summary')).toHaveLength(1);
        await image(page, `local-${theme}.png`);
    });
    test(`1459 empty authorized scope ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        const state = await open(page, { hash: '#/analytics', spaces: [], summary: () => structuredClone(payloads().summary_empty_7d) });
        await expect(page.locator('#dashKpis [data-kpi="notes_received"] .dash-kpi-value')).toHaveText('0');
        await expect(page.locator('#dashKpis [data-kpi="success_rate"] .dash-kpi-value')).toHaveText('—');
        await expect(page.locator('[data-panel="analytics-ranking"]')).toContainText('No spaces have executed operations');
        await image(page, `empty-${theme}.png`);
        expect(state.tool('space_activity_summary')).toHaveLength(1);
    });
    test(`1459 measured history ${theme}`, async ({ page }) => {
        test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
        const fixture = payloads();
        await open(page, { hash: '#/analytics?space=infra', summary: () => structuredClone(fixture.summary_infra_7d) });
        await expect(page.locator('[data-panel="analytics-tokens"]')).toContainText('Measured tokens');
        await expect(page.locator('[data-panel="analytics-tokens"]')).toContainText('reporting');
        await expect(page.locator('[data-panel="analytics-tokens"] [aria-label*="Unavailable"]').first()).toBeVisible();
        await expect(page.locator('[data-panel="analytics-notes"]')).toContainText('incomplete collection coverage');
        await image(page, `measured-${theme}.png`);
    });
}

test('1459 thirty-day charts remain readable in the production layout', async ({ page }) => {
    test.skip(!REACT_ENTRY, 'The visual reference is the React product build.');
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, { hash: '#/analytics?window=30d' });
    await expect(page.locator('[data-panel="analytics-tokens"] .hm-analytics-day')).toHaveCount(30);
    await expect(page.locator('[data-panel="analytics-notes"] .hm-analytics-row')).toHaveCount(30);
    expect(await noOverflow(page)).toBe(true);
    await image(page, 'analytics-1440-30d.png');
});
