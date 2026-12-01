import { defineConfig } from '@playwright/test';
import { claimPlaywrightRunner } from './runner-guard.mjs';
import { playwrightTimeout } from './timeout-budget.mjs';
import { REACT_ENTRY } from './fixtures/portal-entry.mjs';

claimPlaywrightRunner();

// Headless chromium, no web server (each spec intercepts every request via
// page.route and serves the real static bundle + controlled API from disk).
export default defineConfig({
    testDir: '.',
    projects: [{ name: REACT_ENTRY ? 'react' : 'legacy' }],
    testMatch: /.*\.spec\.mjs$/,
    fullyParallel: false,
    forbidOnly: !!process.env.CI,
    // #3094 (port of #3070): one retry only in this line's own CI browser lane,
    // which alone sets HM_PLAYWRIGHT_RETRIES=1. It is not keyed on CI: RC
    // qualification of 1.7 candidates runs with CI=true through infrastructure
    // pinned at ci-infra/release-1-7-rc2, whose verifier requires zero retries.
    // A test that passes only on retry is not hidden: ci_playwright_shards.py
    // accepts exactly this retry count and annotates flaky cases.
    retries: process.env.HM_PLAYWRIGHT_RETRIES === '1' ? 1 : 0,
    workers: 1,
    timeout: playwrightTimeout(30_000),
    expect: { timeout: playwrightTimeout(10_000) },
    reporter: 'line',
    use: {
        headless: true,
        actionTimeout: playwrightTimeout(10_000),
        // Chromium refuses to launch as root without --no-sandbox. CI runs the
        // spec inside the Playwright container as root, so it sets PW_NO_SANDBOX;
        // local runs keep the sandbox on.
        launchOptions: process.env.PW_NO_SANDBOX ? { args: ['--no-sandbox'] } : {},
    },
});
