import { test, expect } from '@playwright/test';
import { serveStatic, setup, getOrigin } from './fixtures/analytics-harness.mjs';
import { PORTAL_ENTRY } from './fixtures/portal-entry.mjs';

serveStatic(test);

test('analytics harness serves the selected entry and rejects unrelated paths', async ({ page }) => {
    test.skip(Boolean(process.env.HIVEMIND_DASHBOARD_ORIGIN), 'This test exercises the local fixture server.');
    await setup(page);
    const missing = await page.goto(`${getOrigin()}/unrelated.html`);
    expect(missing.status()).toBe(404);
    const entry = await page.goto(`${getOrigin()}/${PORTAL_ENTRY}#/analytics`);
    expect(entry.status()).toBe(200);
    await expect(page.locator('#portalShellRoot')).toHaveCount(1);
});
