import { playwrightTimeout } from './timeout-budget.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { ORIGIN as HTTP_ORIGIN, RENDERINGS, spaceContrast, graphStatus, headingType, subHeading, HEADING_MEDIUM, HOSTILE, serveSpace } from './fixtures/space-frame-781.mjs';
import { openSpaceSwitch as open } from './fixtures/space-switch-1520.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { REACT_ENTRY, smallTouchTargets, autoRefreshControl } from './fixtures/portal-entry.mjs';

const ORIGIN = HTTP_ORIGIN.replace('http:', 'https:');
const QA = process.env.HIVEMIND_QA1520_DIR;
test.skip(!REACT_ENTRY, 'The public composition belongs to the selected React shell');

async function capture(page, info, name) {
  await page.evaluate(async () => { window.scrollTo(0, 0); await document.fonts.ready; });
  const file = info.outputPath(`${name}.png`);
  await page.screenshot({ path: file, fullPage: true, animations: 'disabled' });
  await info.attach(name, { path: file, contentType: 'image/png' });
  if (QA) { fs.mkdirSync(QA, { recursive: true }); fs.copyFileSync(file, path.join(QA, `${name}.png`)); }
}

test('production route composes all modules and preserves frame and browser history', async ({ page }) => {
  const s = await open(page);
  await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('region', { name: 'Space overview' })).toBeVisible();
  // #2156: SHORT, MID and LONG stay in the header on Overview too, and the tab strip lists Access when it is offered.
  await expect(page.getByRole('tablist', { name: 'Space sections' }).getByRole('tab')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings']);
  await expect(page.locator('[data-space-counts] > div').nth(0)).toHaveText(/^Live notesSHORT/);
  // #2157: the Overview flow is gone; the live Space overview replaces it.
  await expect(page.locator('.hm-overview-segment')).toHaveCount(0);
  expect(s.calls.filter(c => ['space_rules', 'ontology_get', 'admin_list_tokens'].includes(c.tool))).toEqual([]);
  const graph = page.locator('.hm-space-base-graph');
  await graph.evaluate(el => { el.dataset.switchWitness = 'same-node'; });
  const graphReads = s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph === true).length;
  await page.getByRole('tab', { name: 'Short', exact: true }).click();
  await expect(page).toHaveURL(/#\/spaces\/billing-api\/memory\/short$/);
  await expect(page.locator('.hm-space-base-properties > div').nth(3)).toHaveText('DocumentsDOCS24');
  await page.getByRole('tab', { name: 'Mid', exact: true }).click();
  await expect(page).toHaveURL(/\/memory\/mid$/);
  await page.getByRole('button', { name: 'See files tree', exact: true }).click();
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.getByRole('tree', { name: 'Memory Bank structure' })).toHaveCount(1);
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  await expect(graph).toHaveAttribute('data-switch-witness', 'same-node');
  expect(s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph === true)).toHaveLength(graphReads);
  await page.goBack();
  await expect(page.locator('[data-memory-tier="mid"]')).toBeVisible();
  await page.goForward();
  await expect(page.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(graph).toHaveAttribute('data-switch-witness', 'same-node');
  expect(s.errors).toEqual([]);
});

test('the Space header is the same on every tab', async ({ page }) => {
  const s = await open(page, '/settings');
  // #2156: SHORT, MID and LONG stay in the header on every tab, Overview included. Product Designer decision
  // (2026-11-17): the header never varies by tab, so Long and Documents keep the description, ownership and
  // graph preview in place, with no "Space details" disclosure.
  const tabNames = ['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings'];
  for (const tab of tabNames) {
    await page.getByRole('tab', { name: tab, exact: true }).click();
    await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('[data-space-counts]')).toBeVisible();
    for (const [index, label] of [[0, /^Live notesSHORT/], [1, /^Bank filesMID/], [2, /^Memory vaultLONG/], [3, /^DocumentsDOCS/]]) {
      await expect(page.locator('[data-space-counts] > div').nth(index)).toHaveText(label);
    }
    // #3325: no tab's header shows "Created by" or "Created"; only a personal space adds an Owner entry.
    await expect(page.locator('[data-space-counts] dt')).toHaveText(['Live notes', 'Bank files', 'Memory vault', 'Documents']);
    await expect(page.locator('.hm-space-base-header')).not.toContainText(/Created/);
    await expect(page.locator('.hm-space-base-header [data-created-by]')).toHaveCount(0);
    await expect(page.locator('.hm-space-base-header .hm-space-base-description')).toBeVisible();
    await expect(page.getByRole('group', { name: 'Space graph', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Space details', exact: true })).toHaveCount(0);
  }
  expect(s.errors).toEqual([]);
});

for (const { label, aliases } of [
  { label: 'rules, overview and memory', aliases: [['rules', 'Settings'], ['overview', 'Overview'], ['memory', 'Short']] },
  { label: 'mid, long and documents', aliases: [['memory/mid', 'Mid'], ['memory/long', 'Long'], ['documents', 'Documents']] },
]) {
  test(`space aliases preserve forward history for ${label}`, async ({ page }) => {
    const s = await open(page);
    // R1-F1: traversal onto a retained alias must not push its canonical URL
    // and discard the forward entry. Initial direct entry does not select().
    for (const [alias, tab] of aliases) {
      await page.goto(`${ORIGIN}/#/spaces/billing-api/${alias}`);
      await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
      const length = await page.evaluate(() => history.length);
      await page.getByRole('tab', { name: 'Activity', exact: true }).click();
      await expect(page).toHaveURL(`${ORIGIN}/#/spaces/billing-api/activity`);
      await page.goBack();
      await expect(page).toHaveURL(`${ORIGIN}/#/spaces/billing-api/${alias}`);
      await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
      expect(await page.evaluate(() => history.length)).toBe(length + 1);
      await page.goForward();
      await expect(page).toHaveURL(`${ORIGIN}/#/spaces/billing-api/activity`);
      await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
    }
    expect(s.errors).toEqual([]);
  });
}

test('the former LONG catalogue redirects to Documents', async ({ page }) => {
  // #1693: the former LONG catalogue and jobs routes are replaced by the Documents tab, not kept as aliases.
  const s = await open(page);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/long/documents`);
  await expect(page).toHaveURL(`${ORIGIN}/#/spaces/billing-api/documents`);
  await expect(page.getByRole('tab', { name: 'Documents', exact: true })).toHaveAttribute('aria-selected', 'true');
  expect(s.errors).toEqual([]);
});

// #2122/#2124: Access stays informational for an agent or an unknown or personal space.
// Verify the route, type-dependent copy, no controls or additional tool reads,
// and no rendering for a refused space.
for (const viewport of [{ name: 'desktop', width: 1440, height: 900 }, { name: 'narrow-desktop', width: 1024, height: 768 }, { name: 'mobile', width: 390, height: 844 }]) {
  test(`Access placeholder follows the space type and visibility on ${viewport.name} (#2122)`, async ({ page }, info) => {
    // 6-8 s locally, up to 21 s at the end of the nightly shard: the larger of 3x local and 1.5x the longest nightly (#2852).
    test.setTimeout(45_000);
    await page.setViewportSize(viewport);
    const s = await open(page);
    await expect(page.locator('.hm-space-base-tabs [role="tab"]')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Access', 'Settings']);
    await expect(page.getByRole('region', { name: 'Space overview' })).toBeVisible();
    // Let the entry reads settle so the reference set holds every common read.
    await expect.poll(async () => { const count = s.calls.length; await page.waitForTimeout(400); return s.calls.length === count; }).toBe(true);
    const before = s.calls.length;
    await page.getByRole('tab', { name: 'Access', exact: true }).click();
    await expect(page).toHaveURL(`${ORIGIN}/#/spaces/billing-api/access`);
    const panel = page.getByRole('tabpanel');
    const placeholder = panel.locator('[data-space-access]');
    // A space_info without a stored type is never presented as an ordinary space.
    await expect(placeholder).toHaveAttribute('data-space-access', 'unknown');
    await expect(placeholder.getByRole('heading', { level: 2 })).toHaveText('Access management is coming');
    await expect(placeholder).toContainText('who can use this space');
    await expect(placeholder).not.toContainText('other users and groups');
    await capture(page, info, `2122-access-unknown-${viewport.name}`);
    // No invitation, rights, linked space, filter, dry-run or publication control.
    await expect(panel.locator('button, a[href], input, select, textarea, [role="button"], [role="link"], [role="switch"], [role="checkbox"]')).toHaveCount(0);
    // Selecting a section repeats only the frame's common reads; Access adds no tool of its own.
    await page.waitForTimeout(300);
    const entry = new Set(s.calls.slice(0, before).map(c => c.tool));
    expect(s.calls.slice(before).map(c => c.tool).filter(tool => !entry.has(tool))).toEqual([]);
    // The selected section stays in view; at 1440 px every section fits without scrolling.
    const strip = () => page.locator('.hm-space-base-tabs').evaluate(box => {
      const list = box.querySelector('[role="tablist"]'), tab = box.querySelector('[role="tab"][aria-selected="true"]').getBoundingClientRect();
      const view = (list.scrollWidth > list.clientWidth ? list : box).getBoundingClientRect();
      return { inside: tab.left >= view.left - 1 && tab.right <= view.right + 1, fits: list.scrollWidth <= list.clientWidth + 1 };
    });
    expect((await strip()).inside).toBe(true);
    if (viewport.width >= 1440) expect((await strip()).fits).toBe(true);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    // The tab follows browser history like the other sections.
    await page.getByRole('tab', { name: 'Settings', exact: true }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await page.getByRole('tab', { name: 'Overview', exact: true }).click();
    await page.goBack();
    await page.goBack();
    // A section selected by the URL, not by a click, is also brought into view.
    await expect(page.getByRole('tab', { name: 'Access', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect.poll(async () => (await strip()).inside).toBe(true);
    // An agent session sees sign-in guidance for an ordinary space.
    s.handlers.space_info = async a => ({ status: 'ok', space_id: a.space_id, kind: 'common', description: 'Billing memory',
      created_by: { source: 'legacy_owner', kind: null, id: null, name: 'team-billing' },
      created_at: '2026-09-01T10:00:00Z', live: { notes_count: 4 }, bank: { files_count: 3 }, hive_status_label: 'local_only' });
    await page.locator('#portalRefresh').click();
    await expect(placeholder).toHaveAttribute('data-space-access', 'common');
    // #2810: a common space shows who created it, never as an owner; since #3325 in Settings, not in the header.
    await expect(page.locator('[data-space-counts] dt')).toHaveText(['Live notes', 'Bank files', 'Memory vault', 'Documents']);
    await page.getByRole('tab', { name: 'Settings', exact: true }).click();
    const about = page.getByRole('region', { name: 'About this space', exact: true });
    await expect(about.locator('dt')).toHaveText(['Created by', 'Created']);
    await expect(about.locator('dd').nth(1)).toHaveText('1 Sept 2026');
    // The legacy free label is marked as such; the other provenances follow.
    const createdBy = page.locator('[data-created-by]');
    await expect(createdBy).toHaveAttribute('data-created-by', 'legacy_owner');
    await expect(createdBy).toHaveText('team-billingFrom legacy Owner field');
    const common = s.handlers.space_info;
    for (const [value, source, shown] of [
      [{ source: 'recorded', kind: 'user', id: 'u-2', name: 'Ada Lovelace' }, 'recorded', 'Ada Lovelace'],
      [{ source: 'recorded', kind: 'user', id: 'u-5', name: null }, 'recorded', 'Unnamed account'],
      [{ source: 'restored', kind: null, id: null, name: null }, 'restored', 'Restored from an archive'],
      [{ source: 'restored', kind: 'agent', id: 'a-1', name: 'builder' }, 'restored', 'builderRestored from an archive'],
      [{ source: 'default', kind: 'user', id: 'u-7', name: 'Operator' }, 'default', 'OperatorDefault attribution'],
      [{ source: 'default', kind: 'system', id: null, name: 'System' }, 'default', 'SystemDefault attribution'],
      [{ source: 'legacy_owner', kind: null, id: null, name: HOSTILE }, 'legacy_owner', `${HOSTILE}From legacy Owner field`],
    ]) {
      s.handlers.space_info = async a => ({ ...(await common(a)), created_by: value });
      await page.locator('#portalRefresh').click();
      await expect(createdBy).toHaveAttribute('data-created-by', source);
      await expect(createdBy).toHaveText(shown);
      await expect(about.locator('[data-created-by] [data-slot="avatar"]')).toHaveCount(value.kind || source === 'legacy_owner' ? 1 : 0);
    }
    expect(await page.evaluate(() => window.__portal781Xss)).toBeUndefined();
    // No attribution at all: the date alone, with no empty "Created by".
    s.handlers.space_info = async a => ({ ...(await common(a)), created_by: undefined });
    await page.locator('#portalRefresh').click();
    await expect(about.locator('dt')).toHaveText(['Created']);
    await expect(createdBy).toHaveCount(0);
    s.handlers.space_info = common;
    await page.locator('#portalRefresh').click();
    await expect(createdBy).toHaveText('team-billingFrom legacy Owner field');
    await capture(page, info, `3325-settings-common-${viewport.name}`);
    await page.getByRole('tab', { name: 'Access', exact: true }).click();
    await expect(placeholder.getByRole('heading', { level: 2 })).toHaveText('Sign in to view space access');
    await expect(placeholder).toContainText('with a signed-in account');
    await expect(panel.locator('button, a[href], input, select, textarea, [role="button"], [role="link"]')).toHaveCount(0);
    await capture(page, info, `2122-access-common-${viewport.name}`);
    // …and a personal space explains its privacy and the future publication.
    s.handlers.space_info = async a => ({ status: 'ok', space_id: a.space_id, kind: 'personal', display_name: 'Personal space', owner: 'Camille Durand',
      created_by: { source: 'recorded', kind: 'system', id: null, name: 'System' },
      created_at: '2026-09-01T10:00:00Z', live: { notes_count: 4 }, bank: { files_count: 3 }, hive_status_label: 'local_only' });
    await page.locator('#portalRefresh').click();
    await expect(placeholder).toHaveAttribute('data-space-access', 'personal');
    // #2810: a personal space keeps its real owner, which the server reads from the authority store, in the header.
    await expect(page.locator('[data-space-counts] dt')).toHaveText(['Live notes', 'Bank files', 'Memory vault', 'Documents', 'Owner']);
    await expect(page.locator('.hm-space-base-owner').filter({ hasText: 'Camille Durand' })).toHaveCount(1);
    await expect(page.locator('.hm-space-base-header')).not.toContainText(/Created/);
    await page.getByRole('tab', { name: 'Settings', exact: true }).click();
    await expect(page.locator('[data-created-by="recorded"]')).toHaveText('System');
    await page.getByRole('tab', { name: 'Access', exact: true }).click();
    await expect(placeholder.getByRole('heading', { level: 2 })).toHaveText('This personal space is private');
    await expect(placeholder).toContainText('never shared with other users or groups');
    await expect(placeholder).toContainText('publish selected Memory Bank (MID) content to a linked space');
    await expect(panel.locator('button, a[href], input, select, textarea, [role="button"], [role="link"]')).toHaveCount(0);
    await capture(page, info, `2122-access-personal-${viewport.name}`);
    // A refused space never shows the section, on direct entry or after a refresh.
    s.handlers.space_info = async () => ({ status: 'access_denied' });
    await page.locator('#portalRefresh').click();
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(page.locator('[data-space-access]')).toHaveCount(0);
    await page.goto(`${ORIGIN}/#/spaces/billing-api/access`);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
    await expect(page.locator('[data-space-access]')).toHaveCount(0);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
  });
}

// #2122: local mode has no IAM; the section is not offered and its URL keeps the existing local notice.
test('Access is not offered in local mode (#2122)', async ({ page }) => {
  // Same local entry marking as the Operations local fixture (#1458).
  await page.addInitScript(() => {
    const mark = () => { const html = document.documentElement; if (!html) return false; html.dataset.hivemindAuth = 'off'; html.dataset.hivemindEpoch = '1'; return true; };
    if (!mark()) new MutationObserver((_, observer) => { if (mark()) observer.disconnect(); }).observe(document, { childList: true });
  });
  const s = await open(page);
  await expect(page.locator('.hm-space-base-tabs [role="tab"]')).toHaveText(['Overview', 'Short', 'Mid', 'Long', 'Documents', 'Activity', 'Settings']);
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/access'; });
  await expect(page).toHaveURL(`${ORIGIN}/#/spaces`);
  await expect(page.locator('[data-space-access]')).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

test('mobile notices keep the current tab, its strip and every condition reachable (#1966)', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const failed = { job_id: 'failed', space_id: 'billing-api', status: 'failed', agent: 'ops-lesur', requested_by: 'ops-lesur', scope_label: 'Agent: ops-lesur',
    requested_at: '2026-10-31T08:00:00Z', started_at: '2026-10-31T08:00:00Z', finished_at: '2026-10-31T08:00:00Z' };
  // The opening view, as a person first sees it.
  const s = await open(page, '/documents', { expandDetails: false, lane: { space_id: 'billing-api', queued_jobs: [], latest_jobs: [failed] } });
  // Group two failures and a paused transfer with a confirmed capture backlog.
  const automation = { archive_enabled: false };
  s.responses.graph_status = { ...s.responses.graph_status, mid_automation: automation, mid_archive_projection: { readable: true, pending: 1, blocked: 1, failures: 4 } };
  s.responses.long_pending_list = { ...pending1872, automation };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-alert-kind]')).toHaveCount(3);
  await page.evaluate(() => { window.scrollTo(0, 0); document.querySelector('[data-slot="app-shell-main"]')?.scrollTo(0, 0); });
  const positions = async () => page.evaluate(() => {
    const top = el => Math.round(el.getBoundingClientRect().top + scrollY), box = document.querySelector('.hm-space-base-tabs'), panel = document.querySelector('[role="tabpanel"]:not([hidden])');
    return { tabsTop: top(box), tabsBottom: top(box) + Math.round(box.getBoundingClientRect().height), panelTop: top(panel),
      selected: document.querySelector('[role="tab"][aria-selected="true"]').textContent, overflow: document.documentElement.scrollWidth - innerWidth };
  });
  const opening = await positions();
  await info.attach('1966-positions', { body: JSON.stringify({ viewport: [390, 844], ...opening }, null, 2), contentType: 'application/json' });
  expect(opening.selected).toBe('Documents');
  expect(opening.tabsBottom, 'the whole tab strip is in the opening view').toBeLessThanOrEqual(844);
  expect(opening.overflow).toBeLessThanOrEqual(0);
  // The only banner in view is the one that concerns Documents; the two others are grouped, with a count and their worst severity.
  await expect(page.locator('[data-alert-kind]:visible')).toHaveAttribute('data-alert-kind', 'captures-blocked');
  const group = page.getByRole('button', { name: '2 other space conditions: 1 critical, 1 notice', exact: true });
  await expect(group).toHaveAttribute('aria-expanded', 'false');
  expect(await smallTouchTargets(page, '.hm-overview-alerts button')).toEqual([]);
  // Tabs precede the graph in the DOM and in the single column, so focus order follows the picture.
  // The header graph follows the tabs on Documents too: the header is the same on every tab.
  expect(await page.evaluate(() => {
    const tabs = document.querySelector('.hm-space-base-tabs'), graph = document.querySelector('.hm-space-base-graph');
    return !graph || !!(tabs.compareDocumentPosition(graph) & Node.DOCUMENT_POSITION_FOLLOWING) && tabs.getBoundingClientRect().bottom <= graph.getBoundingClientRect().top + 1;
  })).toBe(true);
  await capture(page, info, '1966-mobile-documents-closed');
  // Keyboard: the grouped conditions are one activation away and keep scope, date, action and dismissal.
  await group.focus(); await page.keyboard.press('Enter');
  await expect(group).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(3);
  const failure = page.locator('[data-alert-kind="consolidation-failed"]');
  await expect(failure).toContainText('Concerns SHORT · MID · Failed 31 Oct 2026, 08:00 UTC');
  await expect(failure.getByRole('button', { name: 'Inspect consolidation', exact: true })).toBeVisible();
  await expect(page.locator('[data-alert-kind="transfer-off"]')).toContainText('Concerns MID · LONG');
  await expect.poll(() => page.locator('.hm-overview-alert-group [data-slot="collapsible-panel"]').evaluate(el => Math.abs(el.getBoundingClientRect().height - el.scrollHeight) < 1)).toBe(true);
  expect(await smallTouchTargets(page, '.hm-overview-alerts button')).toEqual([]);
  await capture(page, info, '1966-mobile-documents-open');
  // Dismissal inside the group is the existing one: the count follows and the dismissed condition can be restored.
  await failure.getByRole('button', { name: 'Dismiss Consolidation failed', exact: true }).click();
  await expect(failure).toHaveCount(0);
  await expect(page.getByRole('button', { name: '1 other space condition: 1 notice', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Show 1 dismissed', exact: true }).click();
  await expect(page.getByRole('button', { name: '2 other space conditions: 1 critical, 1 notice', exact: true })).toBeVisible();
  // Wider layouts keep every condition that concerns Documents in place and group only the off-topic one.
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(3); // the group is still open, as the user left it
  await page.getByRole('button', { name: '1 other space condition: 1 critical', exact: true }).click();
  await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(2);
  await expect(page.locator('[data-alert-kind]:visible')).toHaveText([/MID captures blocked/, /MID transfer to LONG is off/]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('[data-alert-kind]:visible')).toHaveCount(1);
  expect(s.errors).toEqual([]);
});

test('copy space ID reports only confirmed current-mount clipboard success', async ({ page }) => {
  await page.addInitScript(() => {
    window.__copies = [];
    window.__copyFeedback = [];
    new MutationObserver(records => {
      for (const { target } of records) if (target.matches?.('.hm-space-base-title button') && target.title === 'Copied') {
        window.__copyFeedback.push(window.__clipboardMode);
      }
    }).observe(document, { subtree: true, attributes: true, attributeFilter: ['title'] });
    window.__clipboardMode = 'success';
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: value => {
      window.__copies.push(value);
      if (window.__clipboardMode === 'fail') return Promise.reject(new Error('denied'));
      if (window.__clipboardMode === 'pending') return new Promise(resolve => { window.__finishCopy = resolve; });
      return Promise.resolve();
    } } });
  });
  const s = await open(page);
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
  // The title also carries the TV shortcut (#2145, #2157); the copy control's own name changes while it reports.
  const copy = page.locator('.hm-space-base-title button:not([aria-label="Open TV mode"])');
  await expect(copy).toHaveAttribute('title', 'Copy space ID');
  await expect(copy).toHaveAccessibleName('Copy billing-api');
  await copy.click();
  await expect(copy).toHaveAttribute('title', 'Copied');
  await expect(copy).toHaveAccessibleName('Copied');
  await expect(page.locator('.hm-space-base-copy-status')).toHaveText('Copied');
  expect(await page.evaluate(() => window.__copies)).toEqual(['billing-api']);
  await expect(copy).toHaveAttribute('title', 'Copy space ID', { timeout: playwrightTimeout(2500) });
  await page.evaluate(() => { window.__clipboardMode = 'fail'; });
  await copy.click();
  await expect(copy).toBeEnabled();
  await expect(copy).toHaveAccessibleName('Copy billing-api');
  await expect(page.locator('.hm-space-base-copy-status')).toBeEmpty();
  await page.evaluate(() => { window.__clipboardMode = 'unavailable'; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined }); });
  await copy.click();
  await expect(copy).toBeEnabled();
  await expect(copy).toHaveAttribute('title', 'Copy space ID');
  await page.evaluate(() => {
    window.__clipboardMode = 'pending';
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: () => new Promise(resolve => { window.__finishCopy = resolve; }) } });
  });
  await copy.click();
  await expect(copy).toBeDisabled();
  await page.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(page.locator('[data-space-base]')).toHaveCount(0);
  await page.evaluate(() => { window.__finishCopy(); });
  await page.evaluate(() => { location.hash = '#/spaces/billing-api'; });
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
  await expect(copy).toHaveAttribute('title', 'Copy space ID');
  await expect(page.locator('.hm-space-base-copy-status')).toBeEmpty();
  // Negative-state web-first assertions alone can wait out the 1500ms badge.
  // Record every actual success transition, including a false transient one.
  expect(await page.evaluate(() => window.__copyFeedback)).toEqual(['success']);
  expect(s.errors).toEqual([]);
});

test('public Markdown keeps the independent HM-AUD-07 command boundary', async ({ page }) => {
  const s = await open(page);
  // Reuse the legacy HM-AUD-07 hostile command and independent sanitizer bypass
  // against the newly public renderers, including Settings preview and MID.
  const content = '<a href="#/spaces/billing-api/settings" title="Document link" DATA-ACTION="run" data-tool="admin_update_token" data-args="{}"><strong>Read document</strong></a>';
  s.responses.space_rules = { status: 'ok', rules: content };
  s.bank['activeContext.md'] = content;
  const directMarkdownId = 'doc-0004';
  s.long.contents[directMarkdownId] = { content };
  for (const surface of ['Rules', 'Preview', 'MID', 'Documents']) {
    let region;
    if (surface === 'Rules' || surface === 'Preview') {
      await page.getByRole('tab', { name: 'Settings', exact: true }).click();
      if (surface === 'Preview') {
        await page.getByRole('button', { name: 'Edit', exact: true }).click();
        await page.getByRole('button', { name: 'Preview', exact: true }).click();
      }
      region = page.locator('.hm-space-settings-markdown');
    } else if (surface === 'MID') {
      await page.getByRole('tab', { name: 'Short', exact: true }).click();
      await page.getByRole('tab', { name: 'Mid', exact: true }).click();
      await page.getByRole('row', { name: 'Read activeContext.md', exact: true }).click();
      region = page.locator('[data-document-content]');
    } else {
      await page.getByRole('tab', { name: 'Documents', exact: true }).click();
      await page.locator(`[data-document-key="${directMarkdownId}"]`).click();
      region = page.locator('.hm-ldocs-markdown');
    }
    const link = region.getByRole('link', { name: 'Read document', exact: true });
    await expect(link).toBeVisible();
    await expect(region.locator('[data-action], [data-tool], [data-args]')).toHaveCount(0);
    await expect(link).toHaveAttribute('href', '#/spaces/billing-api/settings');
    await expect(link).toHaveAttribute('title', 'Document link');
    await link.evaluate(el => {
      el.dataset.action = 'run'; el.dataset.tool = 'admin_update_token'; el.dataset.args = '{}';
      // Isolate the command boundary from ordinary link navigation; do not stop
      // bubbling, which must reach the actual global switchboard.
      el.addEventListener('click', event => event.preventDefault());
    });
    await page.waitForLoadState('networkidle');
    const before = s.calls.length;
    await link.locator('strong').click();
    await page.waitForLoadState('networkidle');
    expect(s.calls.length, `${surface}: nested command click`).toBe(before);
    await link.press('Enter');
    await page.waitForLoadState('networkidle');
    expect(s.calls.length, `${surface}: keyboard command click`).toBe(before);
    await link.evaluate(el => { el.dataset.action = 'sd-edit-rules'; });
    await link.click();
    await expect(page.locator('#sdRulesInput')).not.toBeVisible();
    await expect(page.locator('#adminModal')).not.toBeVisible();
    if (surface === 'Preview') await page.getByRole('button', { name: 'Cancel', exact: true }).click();
    else if (surface === 'MID' || surface === 'Documents') await page.keyboard.press('Escape');
  }
  // Rejecting document commands must leave the real current controls usable.
  await page.getByRole('tab', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Edit', exact: true }).click();
  await expect(page.getByRole('textbox', { name: 'Consolidation rules', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  expect(s.calls.filter(call => call.tool === 'admin_update_token')).toEqual([]);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`composed production page ${rendering.name} ${theme}`, async ({ page }, info) => {
    // 6 s locally, up to 22 s at the end of the nightly shard: the larger of 3x local and 1.5x the longest nightly (#2852).
    test.setTimeout(45_000);
    await page.setViewportSize(rendering);
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const s = await open(page);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    // #2157: the Overview is the live Space overview (its own oracles are in admin_space_overview_1514).
    await expect(page.getByRole('region', { name: 'Space overview', exact: true })).toBeVisible();
    await expect(page.locator('.hm-overview-brief-lead, .hm-overview-connector')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Explore the knowledge graph', exact: true })).toBeVisible();
    for (const [tab, tier] of [['overview'], ['memory', 'short'], ['memory', 'mid'], ['memory', 'long'], ['documents'], ['activity'], ['settings']]) {
      if (tab !== 'overview' && tab !== 'memory') await page.getByRole('tab', { name: tab[0].toUpperCase() + tab.slice(1), exact: true }).click();
      if (tier) await page.getByRole('tab', { name: { short: 'Short', mid: 'Mid', long: 'Long' }[tier], exact: true }).click();
      // #1693: LONG shows the Memory Vault's counts; the document catalogue is the Documents tab.
      if (tier === 'long') await expect(page.locator('.hm-lmem')).toBeVisible();
      if (tab === 'documents') {
        const directIds = s.long.documents.filter(doc => doc.origin === 'document').map(doc => doc.document_id).sort();
        const rows = page.locator('.hm-ldocs [data-document-key]');
        // Compare identities so an archived row cannot replace a direct document.
        await expect.poll(() => rows.evaluateAll(nodes => nodes.map(node => node.dataset.documentKey).sort())).toEqual(directIds);
      }
      if (tab === 'settings') await expect(page.getByRole('table', { name: 'Space access' })).toContainText('Codex');
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      expect((await spaceContrast(page, '[data-space-base]')).failures).toEqual([]);
      expect(await smallTouchTargets(page, '[data-space-base] button[data-slot="button"]')).toEqual([]);
      if (tab === 'activity') {
        // #1622: the Activity section starts inside the viewport (its negative margin cancels the frame padding exactly).
        const bounds = await page.locator('.hm-activity').first().evaluate(node => { const rect = node.getBoundingClientRect(); return { left: rect.left, right: rect.right, viewport: innerWidth }; });
        expect(bounds.left).toBeGreaterThanOrEqual(0);
        expect(bounds.right).toBeLessThanOrEqual(bounds.viewport);
      }
      await capture(page, info, `1520-${tab}${tier ? '-' + tier : ''}-${rendering.name}-${theme}`);
    }
    await compareDashboardDesignSystem(page, `1520-settings-${rendering.name}-${theme}`, null,
      { scope: '[data-space-settings] .hm-coss', minimum: 20, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
    await page.getByRole('button', { name: 'Check size', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Memory Bank size' })).toContainText('3 files checked');
    await capture(page, info, `1520-dialog-${rendering.name}-${theme}`);
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: 'Explore the knowledge graph', exact: true }).click();
    await expect(page.getByRole('dialog').getByRole('heading', { name: /Knowledge graph/ })).toBeVisible();
    await capture(page, info, `1520-explorer-${rendering.name}-${theme}`);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('button', { name: 'Explore the knowledge graph', exact: true })).toBeFocused();
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
  });
}

test('direct Memory, Rules and Activity entry preserves intended panels and read-only access', async ({ page }) => {
  const s = await open(page, '/memory/long', { permissions: ['read'] });
  await expect(page.locator('[data-memory-tier="long"]')).toBeVisible();
  await page.goto(`${ORIGIN}/#/spaces/billing-api/rules`);
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0);
  expect(s.calls.filter(c => c.tool === 'admin_list_tokens')).toEqual([]);
  expect(s.calls.filter(c => c.tool === 'backup_list')).toEqual([]);
  expect(s.refusals).toEqual([]);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/activity`);
  await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
  expect(s.errors).toEqual([]);
});

test('refresh failure, denied data, route replacement and session expiry stay scoped', async ({ page }, info) => {
  const s = await open(page, '/memory/mid');
  await expect(page.getByRole('row', { name: 'Read activeContext.md', exact: true })).toBeVisible();
  const release = s.hold('bank_read');
  await page.getByRole('row', { name: 'Read progress.md', exact: true }).click();
  await expect(page.locator('.hm-archive-shelf-reader')).toContainText('Loading progress.md');
  await page.evaluate(() => { location.hash = '#/spaces/other-space'; });
  await expect(page.locator('[data-space-base="other-space"]')).toBeVisible();
  release();
  await expect(page.locator('.hm-archive-shelf-reader')).toHaveCount(0);
  await expect(page.locator('#portalTopbarCrumbs')).toContainText('other-space');
  s.responses.space_info = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'stale');
  await capture(page, info, '1520-stale');
  s.responses.space_info = { status: 'access_denied' };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
  await expect(page.getByRole('region', { name: 'Space overview' })).toHaveCount(0);
  await capture(page, info, '1520-unauthorized');
  await page.route('**/api/tool', route => route.request().postDataJSON().tool === 'space_info'
    ? route.fulfill({ status: 401, contentType: 'application/json', body: '{"error":"expired"}' }) : route.fallback());
  await page.locator('#portalRefresh').click();
  await expect(page.locator('#loginOverlay')).toBeVisible();
  await expect(page.locator('[data-space-base]')).toHaveCount(0);
  await expect(page.locator('#portalTopbarCrumbs')).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

// #1874: per-space administration has one home. Its historical routes are
// contextual entries: Settings opens with the matching section focused, the
// URL is kept for Back/Forward, and the retired old-frame tabs never render.
test('administration routes open Settings focused on their section', async ({ page }) => {
  const s = await open(page);
  // #2122: `/access` is the Space Access section (see the Access placeholder case), no longer a Settings alias.
  for (const [suffix, section] of [['/backups', 'backups'], ['/maintenance', 'maintenance']]) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api${suffix}`);
    await expect(page.getByRole('tab', { name: 'Settings', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator(`[data-settings-section="${section}"]`)).toBeFocused();
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    await expect(page.locator('.long-host')).toHaveCount(0);
    expect(new URL(page.url()).hash).toBe(`#/spaces/billing-api${suffix}`);
  }
  // #2121: the ontology routes open the content that shows that ontology, never Settings.
  for (const [suffix, tab, scope, title] of [['/long/ontology', 'Long', 'mid_archive', 'Ontology'], ['/documents/ontology', 'Documents', 'document', 'Ontology']]) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api${suffix}`);
    await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator(`[data-ontology-context="${scope}"]`)).toContainText(title);
    // SU-ONTOLOGY (#2698): the Documents tab names the corpus, so its line is titled just "Ontology".
    if (scope === 'document') await expect(page.locator(`[data-ontology-context="${scope}"]`)).not.toContainText('Document ontology');
    // #2699: the Long tab names the corpus too, so the Vault's line is titled "Ontology" in its stripe.
    else await expect(page.locator(`.hm-lmem > .hm-long-ontology [data-ontology-context="${scope}"]`).getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
    await expect(page.locator('[data-space-settings]')).toHaveCount(0);
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    expect(new URL(page.url()).hash).toBe(`#/spaces/billing-api${suffix}`);
  }
  // Same mount: a contextual link refocuses without remounting or rereading the frame.
  await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
  await expect(page.getByRole('heading', { name: 'Consolidation rules', exact: true })).toBeVisible();
  const frame = page.locator('[data-space-base]');
  await frame.evaluate(el => { el.dataset.focusWitness = 'same-mount'; });
  const infos = s.calls.filter(c => c.tool === 'space_info').length;
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/backups'; });
  await expect(page.locator('[data-settings-section="backups"]')).toBeFocused();
  await expect(frame).toHaveAttribute('data-focus-witness', 'same-mount');
  expect(s.calls.filter(c => c.tool === 'space_info')).toHaveLength(infos);
  await page.goBack();
  await expect(page).toHaveURL(/\/settings$/);
  await page.goForward();
  await expect(page.locator('[data-settings-section="backups"]')).toBeFocused();
  // #1927 F3: a historical admin URL has the same corpus on Back and reload.
  for (const [suffix, section] of [['backups', 'backups'], ['maintenance', 'maintenance']]) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api/${suffix}`);
    await page.getByRole('tab', { name: 'Short', exact: true }).click();
    await frame.evaluate(el => { el.dataset.focusWitness = 'same-mount'; });
    const beforeFocus = s.calls.filter(c => c.tool === 'space_info').length;
    // #2121: the ontology links open their content in the same mount; Settings is not entered.
    await page.evaluate(() => { location.hash = '#/spaces/billing-api/long/ontology'; });
    await expect(page.locator('[data-ontology-context="mid_archive"]').getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
    await expect(frame).toHaveAttribute('data-focus-witness', 'same-mount');
    // Each selection performs its normal metadata read, never a remount.
    expect(s.calls.filter(c => c.tool === 'space_info')).toHaveLength(beforeFocus + 1);
    await page.evaluate(() => { location.hash = '#/spaces/billing-api/documents/ontology'; });
    await expect(page.locator('[data-ontology-context="document"]').getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
    await expect(frame).toHaveAttribute('data-focus-witness', 'same-mount');
    expect(s.calls.filter(c => c.tool === 'space_info')).toHaveLength(beforeFocus + 2);
    await page.goBack(); await expect(page.locator('[data-ontology-context="mid_archive"]').getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
    await page.goBack(); await expect(page.getByRole('tab', { name: 'Short', exact: true })).toHaveAttribute('aria-selected', 'true');
    await page.goBack();
    await expect(page.locator(`[data-settings-section="${section}"]`)).toBeFocused();
    await expect(page.locator('[data-space-settings]')).not.toContainText(/ontology/i);
    await page.reload();
    await expect(page.locator(`[data-settings-section="${section}"]`)).toBeFocused();
    await expect(page.locator('[data-space-settings]')).not.toContainText(/ontology/i);
  }
  expect(s.errors).toEqual([]);
});

test('operational aliases expose one Activity monitor; unrelated destinations retain their capabilities', async ({ page }) => {
  const s = await open(page);
  for (const suffix of ['/documents/jobs', '/long/jobs', '/long/pending', '/consolidation']) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api${suffix}`);
    await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('form', { name: 'Activity history criteria' })).toBeVisible();
    if (suffix === '/consolidation') {
      await expect(page.getByRole('region', { name: 'Space consolidation queue' })).toBeVisible();
      // #2031: the Activity section heading uses the DS heading-medium role.
      expect(await headingType(page.getByRole('heading', { name: 'Consolidation queue', exact: true }))).toMatchObject(HEADING_MEDIUM);
    }
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    await expect(page.locator('.long-host')).toHaveCount(0);
    expect(new URL(page.url()).hash).toBe(`#/spaces/billing-api${suffix}`);
  }
  // Graph and Settings destinations are checked by their respective public-route journeys.
  expect(s.errors).toEqual([]);
});

test('graph aliases open the shared explorer on their own source and return to it', async ({ page }) => {
  const docs = { ...graphStatus({ shape: 'mock' }), archive: false };
  const vault = { ...graphStatus({ shape: 'mock' }), archive: true };
  const s = await open(page, '/documents', { handlers: { graph_status: args => args.archive ? vault : docs } });
  for (const [suffix, source, tab, archive] of [
    ['/documents/graph', 'Documents', 'Documents', false],
    ['/long/graph', 'Memory Vault', 'Long', true],
  ]) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api${suffix}`);
    await expect(page.locator('[data-space-base]')).toHaveCount(1);
    await expect(page.locator('#portalSpaceFrame')).toHaveCount(0);
    await expect(page.locator('.long-host')).toHaveCount(0);
    const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText(source);
    // #2717: the explorer opens on the graph the header already holds, so each memory has exactly one graph read in the
    // session (its entry read) however often the routes alias between them; a switch never reads it again.
    expect(s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph && (c.arguments.archive === true) === archive)).toHaveLength(1);
    await dialog.getByRole('button', { name: 'Close', exact: true }).last().click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('[data-space-base]')).toHaveCount(1);
    await page.goBack();
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText(source);
    await page.goForward();
    await expect(dialog).toHaveCount(0);
  }
  await page.goto(`${ORIGIN}/#/spaces/billing-api/documents`);
  const explore = page.getByRole('button', { name: 'Explore the knowledge graph' });
  await expect(explore).toBeVisible();
  // One graph entry on Documents (#1946): the frame's preview; the catalogue repeats no link to the same explorer.
  await expect(page.locator('[data-documents-tab] a[href*="/graph"]')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Graph, relations and sources' })).toHaveCount(0);
  const reads = s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph).length;
  await explore.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(explore).toBeFocused();
  expect(s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph)).toHaveLength(reads);
  await page.getByRole('tab', { name: 'Activity', exact: true }).click();
  await page.getByRole('tab', { name: 'Documents', exact: true }).click();
  await page.getByRole('button', { name: 'Explore the knowledge graph' }).click();
  await expect(dialog).toBeVisible();
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('tab', { name: 'Activity', exact: true })).toHaveAttribute('aria-selected', 'true');
  expect(s.errors).toEqual([]);
});

test('an empty graph alias offers its existing destinations without claiming a populated view', async ({ page }) => {
  const s = await open(page, '/long/graph', { handlers: { graph_status: args => ({ ...graphStatus({ nodes: 0, truncated: false }), archive: !!args.archive }) } });
  const dialog = page.getByRole('dialog', { name: /Knowledge graph/ });
  await expect(dialog).toContainText('no linked entities');
  await dialog.getByRole('button', { name: 'Open Documents' }).click();
  await expect(page.getByRole('tab', { name: 'Documents', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page).toHaveURL(/\/documents$/);
  await page.goBack();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Open Overview' }).click();
  await expect(page.getByRole('tab', { name: 'Overview', exact: true })).toHaveAttribute('aria-selected', 'true');
  expect(s.errors).toEqual([]);
});

test('a document reader opens the shared graph and resumes the same reader', async ({ page }, info) => {
  const s = await open(page, '/documents');
  await page.locator('[data-document-key="doc-0008"]').click();
  const reader = page.getByRole('dialog').filter({ has: page.locator('[data-long-reader="doc-0008"]') });
  await expect(reader).toBeVisible();
  const content = await reader.locator('[data-long-reader]').innerText();
  const reads = s.calls.filter(c => c.tool === 'long_document_get').length;
  const graphReads = s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph).length;
  await reader.getByRole('button', { name: 'Explore graph' }).click();
  const graph = page.getByRole('dialog', { name: /Knowledge graph/ });
  await expect(graph).toContainText('Documents');
  await capture(page, info, '1873-document-to-graph');
  await graph.getByRole('button', { name: 'Back to document' }).click();
  await expect(graph).toHaveCount(0);
  await expect(reader).toBeVisible();
  expect(await reader.locator('[data-long-reader]').innerText()).toBe(content);
  await expect(reader.getByRole('button', { name: 'Explore graph' })).toBeFocused();
  await capture(page, info, '1873-return-to-document');
  expect(s.calls.filter(c => c.tool === 'long_document_get')).toHaveLength(reads);
  expect(s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph)).toHaveLength(graphReads);
  expect(s.errors).toEqual([]);
});

test('leaving an empty graph for Overview closes the prior document reader', async ({ page }) => {
  const s = await open(page, '/documents', { handlers: { graph_status: args => ({ ...graphStatus({ nodes: 0, truncated: false }), archive: !!args.archive }) } });
  await page.locator('[data-document-key="doc-0008"]').click();
  const reader = page.getByRole('dialog').filter({ has: page.locator('[data-long-reader="doc-0008"]') });
  await expect(reader).toBeVisible();
  await reader.getByRole('button', { name: 'Explore graph' }).click();
  await page.getByRole('dialog', { name: /Knowledge graph/ }).getByRole('button', { name: 'Open Overview' }).click();
  await page.getByRole('tab', { name: 'Documents', exact: true }).click();
  await expect(reader).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

// #1872 extends the public route harness: unlike the dormant Activity witness,
// these assertions exercise the real router, query criteria and browser Back.
test('Activity history criteria, source-isolated pages and focused unknown survive Back', async ({ page }) => {
  const s = await open(page, '/activity?source=documents&family=indexing&status=failed&batch_id=batch-1872', { handlers: {
    long_ingest_list: async args => ({ status: 'ok', jobs: [{ job_id: `job-${args.offset}`, status: 'failed', source_path: 'manual/facts.md', batch_id: args.batch_id }], count: 1, total: 101, offset: args.offset }),
    long_ingest_status: async args => args.job_id === 'missing' ? { status: 'not_found' } : { job_id: args.job_id, status: 'failed', source_path: 'manual/facts.md' },
  } });
  const activity = page.getByRole('region', { name: 'Space activity', exact: true });
  const pages = page.getByRole('navigation', { name: 'Documents ingestion pages' });
  await expect(pages).toContainText('101 in bounded history');
  const nextJobs = pages.getByRole('button', { name: 'Next jobs' });
  const previousJobs = pages.getByRole('button', { name: 'Previous jobs' });
  await nextJobs.focus(); await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/offset=50/);
  await expect(activity.locator('[data-activity-key="indexing:primary:job-50"]')).toBeVisible();
  await expect(activity.getByText('Reading activity…', { exact: true })).toHaveCount(0);
  await expect(nextJobs).toBeFocused();
  await previousJobs.focus(); await page.keyboard.press('Enter');
  await expect(page).not.toHaveURL(/offset=50/);
  await expect(activity.locator('[data-activity-key="indexing:primary:job-0"]')).toBeVisible();
  await expect(activity.getByText('Reading activity…', { exact: true })).toHaveCount(0);
  await expect(previousJobs).toBeFocused();
  await nextJobs.focus(); await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/offset=50/);
  await expect(activity.locator('[data-activity-key="indexing:primary:job-50"]')).toBeVisible();
  await expect(activity.getByRole('table', { name: 'Activity', exact: true })).toContainText('manual/facts.md');
  const requestsBeforeInspector = s.calls.length;
  await activity.getByRole('button', { name: 'Details manual/facts.md', exact: true }).click();
  await expect(page).toHaveURL(/job=job-50/);
  await expect(page.getByRole('dialog', { name: 'Indexing', exact: true })).toContainText('job-50');
  expect(s.calls).toHaveLength(requestsBeforeInspector);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page).toHaveURL(/offset=50/);
  await expect(activity.locator('[data-activity-key="indexing:primary:job-50"]')).toBeVisible();
  expect(s.calls).toHaveLength(requestsBeforeInspector);
  await page.goBack();
  await expect(page).not.toHaveURL(/offset=50|job=/);
  await page.goForward();
  await expect(page).toHaveURL(/offset=50/);
  await expect(activity.locator('[data-activity-key="indexing:primary:job-50"]')).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(s.calls.filter(c => c.tool === 'graph_status' && c.arguments.include_graph === false)).toHaveLength(1);
  expect(s.calls.filter(c => c.tool === 'long_pending_list')).toHaveLength(1);
  expect(s.calls.filter(c => c.tool === 'long_ingest_list' && c.arguments.limit === 50).every(c => !c.arguments.archive && c.arguments.batch_id === 'batch-1872' && c.arguments.status === 'failed')).toBe(true);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/activity?source=vault&family=indexing&job=missing`);
  await expect(page.getByRole('dialog', { name: 'Operation unknown' })).toContainText('outcome remains unknown');
  expect(s.calls.filter(c => c.tool === 'long_ingest_status').at(-1).arguments).toEqual({ space_id: 'billing-api', job_id: 'missing', archive: true });
  expect(s.calls.filter(c => c.tool === 'long_ingest_cancel')).toHaveLength(0);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

const retained1872 = { preimage_id: 'billing-api/_mid_preimages/retained-1872', created_at: '2026-11-05T12:00:00Z', archive: true,
  blocked: 1, failures: 4, error: 'Provider response rejected', pending_file_count: 3,
  files: [{ bank_path: 'activeContext.md', sha256: 'a'.repeat(64), state: 'failed', job_history: 'not_in_window' }] };
const pending1872 = { status: 'ok', captures: [retained1872], count: 1, capture_count: 1, file_count: 3, limit: 25, offset: 0,
  partial: false, has_more: true, read_at: '2026-11-05T12:00:00Z', automation: { archive_enabled: true } };
test('Activity retries the exact whole capture explicitly and never replays an ambiguous request', async ({ page }) => {
  const s = await open(page, '/long/pending', { handlers: {
    long_pending_list: async args => ({ ...pending1872, offset: args.offset }),
    mid_archive_retry: async () => ({ status: 'error', transport_unconfirmed: true }),
  } });
  await page.getByRole('button', { name: 'Retry capture…', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Retry retained capture' })).toContainText('2 outside this page');
  await page.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toContainText('unknown');
  expect(s.calls.filter(c => c.tool === 'mid_archive_retry').map(c => c.arguments)).toEqual([{ space_id: 'billing-api', preimage_id: retained1872.preimage_id }]);
  await page.locator('#portalRefresh').click();
  await page.getByRole('button', { name: 'Retry capture…', exact: true }).click();
  await page.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toContainText('blocked');
  expect(s.calls.filter(c => c.tool === 'mid_archive_retry')).toHaveLength(1);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

test('1872 a definite capture refusal permits a new explicit attempt and acceptance stays consumed', async ({ page }) => {
  let attempts = 0;
  const s = await open(page, '/activity?source=vault&family=capture', { handlers: {
    long_pending_list: async args => ({ ...pending1872, offset: args.offset }),
    mid_archive_retry: async () => ++attempts === 1
      ? { status: 'error', outcome: 'refused', resumed: false, failure_reason: 'destination_unpinned' }
      : { status: 'ok', outcome: 'accepted', resumed: true },
  } });
  for (const expected of ['refused', 'accepted', 'blocked']) {
    await page.getByRole('button', { name: 'Retry capture…', exact: true }).click();
    await page.getByRole('dialog', { name: 'Retry retained capture' }).getByRole('button', { name: 'Confirm request', exact: true }).click();
    await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toContainText(expected);
  }
  expect(attempts).toBe(2);
  expect(s.calls.filter(call => call.tool === 'mid_archive_retry').map(call => call.arguments)).toEqual([
    { space_id: 'billing-api', preimage_id: retained1872.preimage_id },
    { space_id: 'billing-api', preimage_id: retained1872.preimage_id },
  ]);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`1872 unified monitor ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
    const s = await open(page, '/activity', { handlers: {
      graph_status: async () => ({ ...graphStatus({ shape: 'mock' }), mid_archive_projection: { pending: 3 }, mid_automation: { archive_enabled: true } }),
      long_pending_list: async args => ({ ...pending1872, offset: args.offset }),
      long_ingest_list: async args => ({ status: 'ok', jobs: [{ job_id: args.archive ? 'vault-job' : 'document-job', status: args.status || 'failed', filename: args.archive ? 'Retained MID version' : 'manual/facts.md', progress_percent: 35 }], count: 1, total: 51, offset: args.offset }),
    } });
    await expect(page.getByRole('navigation', { name: 'Retained capture pages' })).toContainText('3 retained files');
    await expect(page.getByRole('region', { name: 'In progress', exact: true })).toContainText('Documents');
    await expect(page.getByRole('region', { name: 'In progress', exact: true })).toContainText('Memory Vault');
    expect(await smallTouchTargets(page, '.hm-activity button[data-slot="button"]')).toEqual([]);
    await capture(page, info, `1872-monitor-${rendering.name}-${theme}`);
    await compareDashboardDesignSystem(page, `1872-monitor-${rendering.name}-${theme}`, null,
      { scope: '.hm-activity .hm-coss', minimum: 20, screen: 'space', outputDir: '/tmp/hivemind-1872-evidence/catalogue' });
    if (rendering.width === 1440) for (const kind of ['focus', 'hover']) await compareDashboardDesignSystem(page,
      `1872-${kind}-${theme}`, { kind, target: '.hm-activity-criteria button[type="submit"]' },
      { scope: '.hm-activity .hm-coss', minimum: 20, screen: 'space', outputDir: '/tmp/hivemind-1872-evidence/catalogue' });
    await page.getByRole('button', { name: 'Details 3 retained files awaiting indexing', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Retained capture', exact: true })).toContainText('Missing job history never establishes success');
    await capture(page, info, `1872-capture-${rendering.name}-${theme}`);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Details 3 retained files awaiting indexing', exact: true })).toBeFocused();
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
  });
}

// The issue's visual contract requires these states in both themes and three
// geometries; the API/action oracles above remain single focused journeys.
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
test(`1872 monitor states ${rendering.name} ${theme}`, async ({ page }, info) => {
  await page.setViewportSize(rendering);
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const empty = { ...pending1872, captures: [], count: 0, capture_count: 0, file_count: 0, has_more: false };
  const s = await open(page, '/activity?source=vault&family=capture', { handlers: { long_pending_list: async () => { await gate; return empty; } } });
  // This matrix drives explicit reads; timer races have their own owners.
  await autoRefreshControl(page).uncheck();
  const activity = page.getByRole('region', { name: 'Space activity', exact: true });
  await expect(activity).toContainText('Reading activity');
  await capture(page, info, `1872-loading-${rendering.name}-${theme}`);
  release();
  await expect(activity).toContainText('No recent operation reported');
  await capture(page, info, `1872-empty-${rendering.name}-${theme}`);
  s.responses.long_pending_list = { ...pending1872, partial: true, capture_count: null, file_count: null, automation: { archive_enabled: false } };
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('Current totals unknown');
  await expect(activity.getByRole('button', { name: 'Retry capture…' })).toBeDisabled();
  await capture(page, info, `1872-partial-disabled-${rendering.name}-${theme}`);
  s.responses.space_info = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'stale');
  await capture(page, info, `1872-stale-${rendering.name}-${theme}`);
  s.responses.long_pending_list = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(activity).toContainText('Retained capture inventory unavailable');
  await expect(activity.getByRole('button', { name: 'Retry capture…' })).toHaveCount(0);
  await capture(page, info, `1872-error-${rendering.name}-${theme}`);
  s.responses.long_ingest_status = { status: 'not_found' };
  await page.evaluate(() => { location.hash = '#/spaces/billing-api/activity?source=vault&family=indexing&job=missing'; });
  await expect(page.getByRole('dialog', { name: 'Operation unknown' })).toBeVisible();
  expect(await smallTouchTargets(page, '[role="dialog"] button[data-slot="button"]')).toEqual([]);
  await capture(page, info, `1872-unknown-${rendering.name}-${theme}`);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Operation unknown' })).toHaveCount(0);
  await expect(activity.getByRole('button', { name: 'Apply criteria', exact: true })).toBeEnabled();
  s.responses.space_info = { status: 'access_denied' };
  const metadataReads = s.calls.filter(call => call.tool === 'space_info').length;
  await page.locator('#portalRefresh').click();
  await expect.poll(() => s.calls.filter(call => call.tool === 'space_info').length).toBe(metadataReads + 1);
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
  await expect(activity).toHaveCount(0);
  await capture(page, info, `1872-unauthorized-${rendering.name}-${theme}`);
  expect(s.calls.filter(call => call.tool === 'mid_archive_retry')).toHaveLength(0);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});
}

test('1872 consolidation launch reuses scope confirmation and focuses its submitted job', async ({ page }) => {
  const s = await open(page, '/activity?family=consolidation', { handlers: {
    bank_consolidate: async () => ({ status: 'queued', space_id: 'billing-api', job_id: 'consol-1872' }),
    bank_consolidation_status: async args => ({ status: 'queued', space_id: 'billing-api', job_id: args.job_id, scope_label: 'All agents', agent: '' }),
  } });
  await page.getByRole('button', { name: 'Start a consolidation', exact: true }).click();
  const confirmation = page.getByRole('dialog', { name: 'Start a consolidation', exact: true });
  await expect(confirmation).toBeVisible();
  await confirmation.getByRole('combobox', { name: 'Notes to consolidate' }).click();
  await page.getByRole('option', { name: 'All agents', exact: true }).click();
  await confirmation.getByRole('button', { name: 'Start a consolidation', exact: true }).click();
  await expect(page).toHaveURL(/family=consolidation&job=consol-1872/);
  await expect(page.getByRole('dialog', { name: 'Consolidation', exact: true })).toContainText('consol-1872');
  expect(s.calls.filter(c => c.tool === 'bank_consolidate').map(c => c.arguments)).toEqual([{ space_id: 'billing-api', agent: '' }]);
  expect(s.calls.filter(c => c.tool === 'bank_consolidation_status').at(-1).arguments).toEqual({ job_id: 'consol-1872' });
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});


for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
test(`1872 pending files preserve document versions ${rendering.name} ${theme}`, async ({ page }, info) => {
  await page.setViewportSize(rendering);
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  const sha = 'b'.repeat(64), legacy = { ...retained1872, preimage_id: 'billing-api/legacy', archive: false };
  const jobs = [
    { job_id: 'settled', source_path: 'settled.md', sha256: sha, status: 'succeeded' },
    { job_id: 'old-failed', source_path: 'settled.md', sha256: sha, status: 'failed' },
    { job_id: 'waiting', source_path: 'waiting.md', sha256: sha, status: 'queued' },
    { job_id: 'duplicate', source_path: 'waiting.md', sha256: sha, status: 'failed' },
  ];
  const s = await open(page, '/long/pending', { handlers: {
    long_ingest_list: async args => { const selected = args.status ? jobs.filter(job => job.status === args.status) : jobs;
      return { status: 'ok', jobs: selected, total: selected.length, count: selected.length, offset: 0 }; },
    long_pending_list: async () => ({ ...pending1872, count: 2, captures: [legacy, retained1872], capture_count: 2, file_count: 6 }),
  } });
  const activity = page.getByRole('region', { name: 'Space activity', exact: true });
  await expect(page.getByRole('region', { name: 'Pending document versions' })).toContainText('1 pending document version observed');
  await expect(activity).toContainText('waiting.md');
  await expect(activity.getByRole('table', { name: 'Activity', exact: true })).not.toContainText('settled.md');
  await expect(activity).toContainText('Documents · legacy MID capture');
  await expect(activity).toContainText('Memory Vault · MID capture');
  await capture(page, info, `1872-pending-${rendering.name}-${theme}`);
  expect(await smallTouchTargets(page, '.hm-activity button[data-slot="button"]')).toEqual([]);
  expect(s.calls.filter(c => c.tool === 'long_pending_list')).toHaveLength(1);
  expect(s.calls.filter(c => c.tool === 'long_ingest_list' && c.arguments.limit === 50).map(c => c.arguments)).toEqual([{ space_id: 'billing-api', limit: 50, offset: 0 }]);
  await page.getByRole('combobox', { name: 'Activity source' }).click();
  await page.getByRole('option', { name: 'Documents', exact: true }).click();
  await page.getByRole('button', { name: 'Apply criteria' }).click();
  await expect(activity).toContainText('Documents · legacy MID capture');
  await expect(activity).not.toContainText('Memory Vault · MID capture');
  await expect(activity).toContainText('Inventory totals combine destinations');
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});
}


test('the retired status pages open their content in the Space frame', async ({ page }) => {
  const s = await open(page);
  for (const [old, hash, content] of [['/long/overview', '/memory/long', '[data-lmem-state]'], ['/long', '/memory/long', '[data-lmem-state]'],
    ['/documents/overview', '/documents', '[data-documents-tab]']]) {
    await page.goto(`${ORIGIN}/#/spaces/billing-api${old}`);
    await expect.poll(() => new URL(page.url()).hash).toBe(`#/spaces/billing-api${hash}`);
    await expect(page.locator('[data-space-base]')).toHaveCount(1);
    await expect(page.locator(content)).toBeVisible();
    await expect(page.locator('.long-host')).toHaveCount(0);
    await page.reload();
    await expect(page.locator('[data-space-base]')).toHaveCount(1);
    await expect(page.locator(content)).toBeVisible();
    expect(new URL(page.url()).hash).toBe(`#/spaces/billing-api${hash}`);
  }
  expect(s.errors).toEqual([]);
});

// #1871: Documents and the Memory Vault explain their own state beside their content. The status comes from the one
// graph_status read the Space already performs: showing it, or opening its diagnostics, reads nothing more.
const STATUS = {
  status: 'ok', connected: true, reachable: true, bound: true, embedded: true, binding: 'embedded',
  graph_stats: { document_count: 12, entity_count: 340, relation_count: 910, entity_types: { Person: 120, Project: 80 } },
  config: { ontology: 'software-development' },
  watermark: { bank_version: 7, commit_id: 'c0ffee', term: 3, provenance: 'push', recorded_at: '2026-10-11T08:14:00Z', flagged: false },
  last_push: '2026-10-11T08:14:00Z', push_count: 3, files_pushed: 9,
  mid_automation: { compaction_enabled: true, archive_enabled: true },
  mid_archive_projection: { pending: 2, readable: true, oldest_at: '2026-09-29T10:00:00Z', blocked: 0, failures: 0 },
};
const statusHandler = (extra = {}, archive = {}) => ({ graph_status: async a => (a.archive ? { status: 'ok', archive: true, connected: true, reachable: true,
  graph_stats: { document_count: 4, entity_count: 9, relation_count: 6 }, ...archive } : { ...STATUS, ...extra }) });
const shot = (...args) => capture(...args);
// #1946: the documentary diagnostics open on demand from the compact status line, in a dialog.
async function openDiagnostics(page, status) {
  await status.getByRole('button', { name: 'Diagnostics', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Documents diagnostics' });
  await expect(dialog).toBeVisible();
  return dialog;
}
async function openManualTransfer(page) {
  const trigger = page.getByRole('button', { name: 'Manual transfer', exact: true });
  if (await trigger.getAttribute('aria-expanded') !== 'true') await trigger.click();
}
const statusReads = s => s.calls.filter(c => c.tool === 'graph_status').length;

test('Documents shows its status beside the catalogue and keeps diagnostics for on demand', async ({ page }, info) => {
  const s = await open(page, '/documents', { handlers: statusHandler({ config: { ontology: 'legacy-ontology' } }) });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Connected and reachable');
  await expect(status.locator('[data-lstat-counts]')).toHaveCount(0);
  await expect(page.locator('.hm-space-document-catalogue > .hm-lstat')).toHaveCount(1);
  await expect(page.locator('.hm-ldocs [data-document-key]').first()).toBeVisible();
  // No second place for the same facts: neither a status page nor a link to one.
  await expect(page.getByRole('link', { name: /status and operations/i })).toHaveCount(0);
  await expect(page.locator('a[href*="/documents/overview"], a[href*="/long/overview"]')).toHaveCount(0);
  await expect(page.getByText('Entities by type')).toBeHidden();
  // One compact status line (#1946): no full-width disclosure band before the catalogue.
  await expect(status.locator('.hm-lstat-line')).toHaveCount(1);
  await expect(status.locator('[data-slot="collapsible-trigger"]')).toHaveCount(0);
  const reads = statusReads(s);
  const diagnostics = await openDiagnostics(page, status);
  await expect(diagnostics.getByText('Entities by type')).toBeVisible();
  const inventory = diagnostics.locator('dl[aria-label="Document graph inventory"] dd');
  await expect(inventory).toHaveText(['12', '340', '910']);
  // #2072: the extraction definition lives under Document ontology, not in the declared configuration.
  await expect(diagnostics).toContainText('The current extraction definition is shown under Document ontology.');
  await expect(diagnostics).not.toContainText('software-development');
  await expect(diagnostics).not.toContainText('legacy-ontology');
  await expect(page.locator('[data-ontology-context="document"]')).toContainText('software-development');
  await expect(diagnostics.getByRole('region', { name: 'Derived watermark' })).toContainText('c0ffee');
  await expect(diagnostics).toContainText('Embedded long runtime');
  expect(statusReads(s)).toBe(reads);
  await capture(page, info, '1871-documents-status');
  await page.keyboard.press('Escape');
  await expect(diagnostics).toHaveCount(0);
  await expect(status.getByRole('button', { name: 'Diagnostics', exact: true })).toBeFocused();
  // Progress of a submission is handed to Activity, by the single, indexing-scoped entry of the destination.
  const tab = page.locator('[data-documents-tab]');
  await expect(tab.getByRole('link', { name: /Activity/ }).or(tab.getByRole('button', { name: /Activity/ }))).toHaveCount(1);
  await status.getByRole('link', { name: 'View indexing in Activity', exact: true }).click();
  await expect(page).toHaveURL(/#\/spaces\/billing-api\/activity\?source=documents&family=indexing$/);
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

for (const [reason, explanation] of [['schema_failure', 'The generated data does not match the expected structure.'], ['unresolved_relation_endpoints', 'Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.']]) {
test(`Memory Vault shows its capture alerts and indexing state without a status page: ${reason}`, async ({ page }, info) => {
  const projection = { pending: 3, readable: true, blocked: 1, failures: 2, error: 'invalid_output',
    oldest_at: '2026-09-29T10:00:00Z', diagnostic: { phase: 'extraction', reason, bank_path: 'notes/a.md', correlation_id: 'corr-1' } };
  const s = await open(page, '/memory/long', { handlers: statusHandler({
    mid_automation: { compaction_enabled: true, archive_enabled: true, file_threshold_bytes: 38000 },
    mid_archive_projection: projection }) });
  const vault = page.locator('[data-lmem-state="ready"]');
  await expect(vault.locator('> .hm-long-ontology').getByRole('heading', { name: 'Ontology', exact: true })).toBeVisible();
  // #2699: the Vault ontology is one stripe on top of the tab, without the card's statistics.
  await expect(vault.locator('> .hm-long-ontology .hm-ontology-line')).toHaveCount(1);
  await expect(vault.locator('.hm-ontology-facts')).toHaveCount(0);
  // #2699: on Long, only capture problems show, as alerts above the archives. The backlog figure, the transfer
  // settings and the capture details are not on this tab; the identified capture's details are in Activity.
  const alerts = vault.locator('.hm-lmem-body > .hm-lstat'), banner = alerts.locator('[data-slot="banner"]');
  await expect(banner.getByText(explanation, { exact: true })).toBeVisible();
  // A summary of three captures cannot attribute one blocked state to this diagnosis.
  await expect(banner).toContainText('We can’t confirm whether another try is planned.');
  await expect(page.locator('[data-lstat="capture"], [data-lstat-pending]')).toHaveCount(0);
  for (const text of ['Captures pending indexing', 'Automatic transfer to LONG', 'Compaction target per file', '38,000 bytes', 'corr-1'])
    await expect(vault).not.toContainText(text);
  await expect(vault.getByRole('button', { name: /^(Capture details|Indexing diagnostic)$/ })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Status and configuration' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'View pending work', exact: true })).toHaveCount(0);
  // The header owns graph navigation; the definition opens here.
  await expect(page.getByRole('link', { name: 'Pending files', exact: true })).toHaveCount(0);
  await expect(page.getByRole('navigation', { name: 'Memory Vault details' })).toHaveCount(0);
  await expect(vault.locator('> .hm-long-ontology').getByRole('button', { name: 'View definition', exact: true })).toBeVisible();
  const [alertsBox, shelfBox] = await Promise.all([alerts.boundingBox(), vault.locator('> .hm-archive-shelf').boundingBox()]);
  expect(alertsBox.y + alertsBox.height, 'the alerts come before the archives').toBeLessThanOrEqual(shelfBox.y);
  // Keep #2029's pause oracle on an identified capture, alongside the aggregate state above.
  const preimage = 'billing-api/2026-10-27T09-21-43-' + 'a'.repeat(32);
  Object.assign(projection, { pending: 1, diagnostic: { ...projection.diagnostic, preimage_id: preimage } });
  await page.locator('#portalRefresh').click();
  await expect(banner).toContainText('Automatic processing is paused. Ask a space manager to check the details and request another try.');
  await expect(banner.getByText(explanation, { exact: true })).toBeVisible();
  const retry = new URL((await banner.getByRole('link', { name: 'View retry status', exact: true }).getAttribute('href')).slice(1), 'https://x');
  expect(retry.pathname).toBe('/spaces/billing-api/activity');
  expect(Object.fromEntries(retry.searchParams)).toMatchObject({ family: 'capture', capture: preimage });
  await alerts.scrollIntoViewIfNeeded();
  await shot(page, info, '1871-vault-status');
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

}
for (const outcome of ['verified', 'uncertain', 'reader']) {
  test(`2028 Memory Vault rebuild ${outcome}`, async ({ page }, info) => {
    let ready = false;
    const hold = { code: 'archive_reindex_required', reason: 'static_profile_mismatch', action: 'long_archive_reindex' };
    const s = await open(page, '/activity?family=pending', { handlers: {
      graph_status: async args => ({
        ...graphStatus({ shape: 'mock' }), space_id: args.space_id, connected: true, reachable: true,
        archive: !!args.archive, embedding_collection: ready ? { state: 'ready' } : { state: 'reindex_required', reason: hold.reason },
        portal_actions: { long_archive_reindex: outcome !== 'reader' && !ready },
        mid_archive_projection: { pending: 1, readable: true, ...(ready ? {} : { hold }) },
        mid_automation: { archive_enabled: true },
      }),
      long_pending_list: async args => ({ ...pending1872, offset: args.offset, captures: [{ ...retained1872, hold }] }),
      long_archive_reindex: async () => {
        ready = outcome === 'verified';
        return ready ? { status: 'ok', phase: 'verified', activated: true, active_state: 'ready' }
          : { status: 'error', phase: 'activated', activated: true, active_state: 'unavailable' };
      },
    } });
    await expect(page.getByRole('button', { name: 'Retry capture…' })).toBeDisabled();
    await page.getByRole('link', { name: 'Open Memory Vault' }).click();
    await expect(page).toHaveURL(/\/memory\/long$/);
    await expect(page.getByText('Memory Vault index needs rebuilding', { exact: true })).toBeVisible();
    await expect(page.getByText('The embedding profile changed.', { exact: false })).toBeVisible();
    // #3511: the notice leads the tab's alerts, above the archives, whoever reads it.
    const vault = page.locator('[data-lmem-state="ready"]');
    const notice = vault.locator('.hm-lmem-body > .hm-lstat').first().locator('[data-slot="banner"]');
    await expect(notice).toContainText('Memory Vault index needs rebuilding');
    const [noticeBox, shelfBox] = await Promise.all([notice.boundingBox(), vault.locator('> .hm-archive-shelf').boundingBox()]);
    expect(noticeBox.y + noticeBox.height, 'the rebuild notice comes before the archives').toBeLessThanOrEqual(shelfBox.y);
    const rebuild = page.getByRole('button', { name: 'Rebuild Memory Vault index…', exact: true });
    if (outcome === 'reader') {
      await expect(rebuild).toHaveCount(0);
    } else {
      await rebuild.click();
      const dialog = page.getByRole('dialog', { name: 'Rebuild Memory Vault index' });
      await expect(dialog).toContainText('billing-api');
      await capture(page, info, `2028-${outcome}-confirm`);
      await dialog.getByRole('button', { name: 'Rebuild index', exact: true }).click();
      await expect(page.getByText(outcome === 'verified' ? 'Memory Vault index ready' :
        'Rebuild outcome unconfirmed', { exact: true })).toBeVisible();
      // The button that opened the dialog is gone: the outcome holds the focus once the dialog has left.
      await expect(dialog).toHaveCount(0);
      await expect(vault.getByRole('group', { name: 'Memory Vault index status' })).toBeFocused();
      if (outcome === 'uncertain') {
        await expect(page.getByText('reload this view', { exact: false })).toBeVisible();
        await page.getByRole('button', { name: 'Refresh status', exact: true }).click();
        await expect(rebuild).toHaveCount(0);
      }
    }
    // #3511: Documents says that its own reindex leaves the Vault index to rebuild, until the Vault is ready.
    await page.getByRole('tab', { name: 'Documents', exact: true }).click();
    const separate = page.locator('[data-lstat="documents"] [data-slot="banner"]').filter({ hasText: 'Memory Vault index needs rebuilding' });
    if (outcome === 'verified') {
      await expect(page.locator('[data-lstat="documents"][data-lstat-state="ready"]')).toBeVisible();
      await expect(separate).toHaveCount(0);
    } else {
      await expect(separate).toContainText('The embedding profile changed. Reindexing documents does not rebuild the Memory Vault index.');
      await separate.getByRole('link', { name: 'Open Memory Vault', exact: true }).click();
      await expect(page).toHaveURL(/\/memory\/long$/);
    }
    expect(s.calls.filter(call => call.tool === 'long_archive_reindex').map(call => call.arguments)).toEqual(
      outcome === 'reader' ? [] : [{ space_id: 'billing-api' }]);
    expect(s.calls.filter(call => ['long_reindex', 'mid_archive_retry'].includes(call.tool))).toEqual([]);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
  });
}

for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`2028 Memory Vault design ${rendering.name} ${theme}`, async ({ page }, info) => {
    test.skip(!process.env.HIVEMIND_STORYBOOK_ORIGIN, 'Requires the pinned design-system Storybook');
    await page.setViewportSize(rendering);
    await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
    await open(page, '/memory/long', { handlers: {
      graph_status: async args => ({
        ...graphStatus({ shape: 'mock' }), space_id: args.space_id, connected: true, reachable: true,
        archive: !!args.archive, embedding_collection: { state: 'reindex_required', reason: 'static_profile_mismatch' },
        portal_actions: { long_archive_reindex: true },
        mid_archive_projection: { pending: 1, readable: true },
        mid_automation: { archive_enabled: true },
      }),
    } });
    const rebuild = page.getByRole('button', { name: 'Rebuild Memory Vault index…', exact: true });
    await expect(rebuild).toBeVisible();
    const label = `2028-vault-${rendering.name}-${theme}`;
    await capture(page, info, label);
    await compareDashboardDesignSystem(page, label, null, { scope: '.hm-lmem .hm-coss', minimum: 5, screen: 'space' });
    await rebuild.click();
    await expect(page.getByRole('dialog', { name: 'Rebuild Memory Vault index' })).toBeVisible();
    await capture(page, info, `${label}-confirm`);
    await compareDashboardDesignSystem(page, `${label}-confirm`, null,
      { scope: '[data-base-ui-portal] .hm-coss', minimum: 3, screen: 'space' });
  });
}

test('an unknown status is never shown as healthy or as zero', async ({ page }) => {
  // The server answered but reported nothing usable: unknown, not "0 documents".
  const s = await open(page, '/documents', { handlers: { graph_status: async () => ({ status: 'ok' }) } });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Connection status unknown');
  await expect(status).toContainText('Graph statistics unavailable');
  await expect(status).not.toContainText(/Connected and reachable|\b0 documents/);
  expect(s.errors).toEqual([]);
});

test('an unreachable explicit runtime fails closed and its endpoint is redacted', async ({ page }) => {
  const s = await open(page, '/documents', { handlers: statusHandler({ reachable: false, binding: 'explicit', error: 'connect ECONNREFUSED',
    config: { url: 'https://user:hunter2@graph.example/api?token=abc', memory_id: 'mem-1', ontology: 'x' } }) });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Explicit long runtime unreachable');
  await expect(status).toContainText('connect ECONNREFUSED');
  await expect(status).toContainText('Graph statistics unavailable');
  const diagnostics = await openDiagnostics(page, status);
  await expect(diagnostics).toContainText('graph.example/api');
  await expect(page.locator('body')).not.toContainText(/hunter2|token=abc/);
  expect(s.errors).toEqual([]);
});

test('a failed status read is an error with a retry, never a healthy or empty state', async ({ page }) => {
  await open(page, '/documents', { handlers: { graph_status: async () => ({ status: 'error', message: 'boom' }) } });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Documents status unavailable');
  await expect(status).not.toContainText('Connected and reachable');
  await expect(status.getByRole('button', { name: 'Refresh' })).toBeVisible();
});

// Carried from the retired LONG overview page (#631, PR640, #1372): the same honesty rules, asserted where the status now lives.
test('a runtime that is not configured keeps its fail-closed alert', async ({ page }) => {
  const s = await open(page, '/documents', { handlers: { graph_status: async () => ({ status: 'ok', connected: false, message: 'No Graph Memory connection is configured' }) } });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Not connected');
  await expect(status).toContainText('Long runtime unavailable');
  await expect(status).toContainText('The required embedded long runtime is not configured for this space.');
  await expect(status).toContainText('No Graph Memory connection is configured');
  await expect(status).not.toContainText('Connected and reachable');
  expect(s.errors).toEqual([]);
});

for (const [name, payload] of [
  ['unreachable', { reachable: false }], ['stats-failed', { reachable: true, graph_stats: null }],
  ['stats-malformed', { reachable: true, graph_stats: [] }], ['reachability-unknown', { reachable: undefined, graph_stats: undefined }],
]) {
  test(`${name} shows one unavailable statistics state and no volumes`, async ({ page }) => {
    await open(page, '/documents', { handlers: { graph_status: async () => ({ status: 'ok', connected: true, binding: 'embedded', ...payload }) } });
    const status = page.locator('[data-lstat="documents"]');
    await expect(status.getByText('Graph statistics unavailable', { exact: true })).toHaveCount(1);
    await expect(status).not.toContainText(/\d+ documents/);
    const diagnostics = await openDiagnostics(page, status);
    await expect(diagnostics.getByText('Entity type distribution is not reported.')).toBeVisible();
  });
}

test('alternate credential queries are redacted and configuration text stays escaped', async ({ page }) => {
  const keys = ['sig', 'signature', 'X-Amz-Signature', 'key', 'auth', 'token', 'ordinary'];
  const secrets = keys.map((_, i) => `secret-value-${i}-${Math.random().toString(16).slice(2)}`);
  const endpoint = new URL('https://graph.example.invalid/v1');
  endpoint.username = 'user-secret-x1'; endpoint.password = 'pass-secret-x2';
  keys.forEach((key, index) => endpoint.searchParams.append(key, secrets[index]));
  secrets.push('user-secret-x1', 'pass-secret-x2');
  const memoryId = '<img src=x onerror="window.__qaXss=1">';
  await open(page, '/documents', { handlers: statusHandler({ binding: 'explicit',
    config: { url: endpoint.href, memory_id: memoryId, ontology: '<img src=x>' } }) });
  const status = page.locator('[data-lstat="documents"]');
  const diagnostics = await openDiagnostics(page, status);
  const text = (await status.textContent()) + (await diagnostics.textContent());
  expect(secrets.some(value => text.includes(value)), 'query and userinfo values must not render').toBe(false);
  await expect(diagnostics).toContainText('https://graph.example.invalid/v1');
  await expect(diagnostics.getByText(memoryId, { exact: true })).toBeVisible();
  await expect(status.locator('img')).toHaveCount(0);
  await expect(diagnostics.locator('img')).toHaveCount(0);
  expect(await page.evaluate(() => window.__qaXss)).toBeUndefined();
});

test('a status read that fails after a good one is shown as unavailable, never as the old healthy state', async ({ page }) => {
  let answer = { ...STATUS };
  await open(page, '/documents', { handlers: { graph_status: async () => answer } });
  const status = page.locator('[data-lstat="documents"]');
  await expect(status).toContainText('Connected and reachable');
  answer = { status: 'read_only', message: '<status temporarily unavailable>' };
  await page.locator('#portalRefresh').click();
  await expect(status).toContainText('Documents status unavailable');
  await expect(status).not.toContainText('Connected and reachable');
  await expect(status.locator('img')).toHaveCount(0);
  await expect(page.locator('.hm-ldocs [data-document-key]').first()).toBeVisible();
});

test('an indexing failure is explained from validated fields only, with its diagnostic on demand', async ({ page }, info) => {
  const captureId = 'billing-api/2026-10-27T09-21-43-' + 'a'.repeat(32);
  const unrelated = 'billing-api/2026-10-27T09-22-43-' + 'b'.repeat(32);
  let projection = { readable: true, pending: 1, error: 'invalid_output', blocked: 0, failures: 1, next_attempt_at: Date.now() / 1000 + 1800,
    diagnostic: { phase: 'extraction', category: 'invalid_response', reason: 'reasoning_only', bank_path: 'activeContext.md', correlation_id: 'corr-1372',
      preimage_id: captureId, observed_at: '2026-10-27T08:16:18Z', provider_text: 'PRIVATE PROVIDER TEXT' } };
  let retained = { ...projection, preimage_id: captureId, created_at: '2026-10-27T08:21:43Z', archive: true, pending_file_count: 1, files: [{ bank_path: 'activeContext.md', sha256: 'a'.repeat(64), state: 'retry_wait', job_history: 'not_in_window' }] };
  const observed = await open(page, '/memory/long', { handlers: {
    graph_status: async a => (a.archive ? { status: 'ok', archive: true, connected: true, reachable: true, graph_stats: { document_count: 4 } }
      : { ...STATUS, mid_archive_projection: projection }),
    long_pending_list: async () => ({ status: 'ok', read_at: new Date().toISOString(), automation: { archive_enabled: true }, captures: [retained, { ...retained, preimage_id: unrelated, pending_file_count: 1, failures: 9, files: [{ bank_path: 'different.md', sha256: 'b'.repeat(64), state: 'running', job_history: 'matched', job_status: 'running', job_id: 'unrelated-latest' }] }], count: retained.files.length + 1, capture_count: 2, file_count: retained.pending_file_count + 1, limit: 25, offset: 0, partial: false, has_more: false }),
    long_ingest_list: async () => ({ status: 'ok', jobs: [{ job_id: 'unrelated-latest', status: 'running', source_path: 'different.md', preimage_id: unrelated }], count: 1, total: 1 }),
    mid_archive_retry: async () => {
      retained = { ...retained, error: null, failures: 0, blocked: 0, next_attempt_at: 0,
        files: retained.files.map(file => ({ ...file, state: 'pending', job_status: null, job_history: 'not_recorded', job_id: null })) };
      projection = { ...projection, error: null, failures: 0, next_attempt_at: 0, diagnostic: null };
      return { status: 'ok', outcome: 'accepted', resumed: true };
    },
  } });
  // #2699: Long shows the capture problem as an alert above the archives; its diagnostic is on demand in the capture's
  // Activity details, one link away, and never on the Long tab.
  const capture = page.locator('.hm-lmem-body > .hm-lstat'), banner = capture.locator('[data-slot="banner"]');
  const drawer = page.getByRole('dialog', { name: 'Retained capture', exact: true });
  const openDiagnostic = async () => {
    await banner.getByRole('link', { name: 'View retry status', exact: true }).click();
    await expect(page).toHaveURL(new RegExp('capture=' + encodeURIComponent(captureId)));
    await expect(drawer).toBeVisible();
    await drawer.getByRole('button', { name: 'Indexing diagnostic' }).click();
    return drawer;
  };
  // Activity's "Reported operation details" is the server's own record, shown raw on purpose; everything the drawer
  // renders from it says nothing of the provider's text.
  const rendered = drawer => drawer.evaluate(node => { const copy = node.cloneNode(true);
    copy.querySelectorAll('pre.hm-activity-source').forEach(pre => pre.closest('details').remove()); return copy.textContent; });
  const backToLong = async () => { await page.keyboard.press('Escape'); await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`); await expect(banner).toBeVisible(); };
  await expect(banner).toContainText('We couldn’t finish preparing this saved memory for search. Your saved files are unchanged.');
  await expect(banner).toContainText('Hivemind will retry periodically. You don’t need to do anything.');
  await expect(banner).toContainText('Next indexing retry:');
  await expect(banner).toContainText('Failed attempts: 1');
  await expect(banner).not.toContainText(/inference|embedding|Document extraction/);
  await expect(page.locator('.hm-lmem')).not.toContainText('PRIVATE PROVIDER TEXT');
  await expect(page.locator('.hm-lmem')).not.toContainText('corr-1372');
  await expect(page.locator('.hm-lmem').getByRole('button', { name: /^(Capture details|Indexing diagnostic)$/ })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await shot(page, info, '1416-ux2-vault-scheduled');
  let details = await openDiagnostic();
  await expect(details.getByText('corr-1372', { exact: true })).toBeVisible();
  await expect(details).toContainText('inference_invalid_response');
  await expect(details).toContainText('The model returned no usable answer');
  await expect(details).toContainText('Document extraction · activeContext.md');
  expect(await rendered(details)).not.toContain('PRIVATE PROVIDER TEXT');
  await backToLong();
  const failedProjection = projection;
  for (const pending of [1, 3]) {
    projection = { readable: true, pending, error: null, diagnostic: null, failures: 0, next_attempt_at: 0 };
    await page.locator('#portalRefresh').click();
    await expect(banner).toContainText(`${pending} saved memor${pending === 1 ? 'y is' : 'ies are'} waiting`);
    await expect(banner).not.toContainText(/failure|again|another try|manager|Failed attempts/);
    await expect(banner.getByRole('link', { name: 'View retry status' })).toHaveCount(0);
    await expect(page.locator('.hm-lmem').getByRole('button', { name: 'Indexing diagnostic' })).toHaveCount(0);
    await shot(page, info, `1416-r7-nominal-${pending}`);
  }
  projection = failedProjection;
  const retainedBefore = retained;
  for (const category of ['unavailable', 'timeout']) {
    projection = { ...projection, error: category === 'timeout' ? 'projection_unavailable' : 'inference_unavailable',
      diagnostic: { phase: 'embedding', category, correlation_id: 'embedding-502', bank_path: 'activeContext.md', preimage_id: captureId } };
    retained = { ...retainedBefore, error: projection.error, diagnostic: projection.diagnostic };
    await page.locator('#portalRefresh').click();
    await expect(banner).not.toContainText(/inference|embedding/);
    await expect(banner).toContainText('Hivemind will retry periodically.');
    await expect(banner).not.toContainText('paused');
    await expect(page.locator('.hm-lmem')).not.toContainText('embedding-502');
    await shot(page, info, `1416-ux2-embedding-${category}`);
    details = await openDiagnostic();
    await expect(details).toContainText(category === 'timeout' ? 'The inference request timed out.' : 'The inference service is unavailable.');
    await expect(details).toContainText('Document embedding · activeContext.md');
    await expect(details.getByText('embedding-502', { exact: true })).toBeVisible();
    await expect(details.getByText(`inference_${category}`, { exact: true })).toBeVisible();
    await backToLong();
  }
  retained = retainedBefore;
  // A global earliest retry can belong to a different capture. It must not be
  // described as this capture's schedule, nor as a currently running operation.
  projection = { ...projection, pending: 2, failures: 9, latest_job: { job_id: 'unrelated-latest', status: 'running', preimage_id: unrelated } };
  await page.locator('#portalRefresh').click();
  await expect(banner).toContainText('We can’t confirm whether another try is planned.');
  await expect(banner).not.toContainText('Next indexing retry:');
  await expect(banner).not.toContainText('Failed attempts');
  await banner.getByRole('link', { name: 'View retry status', exact: true }).click();
  await expect(page).toHaveURL(new RegExp('capture=' + encodeURIComponent(captureId)));
  await expect(drawer).toBeVisible(); await expect(drawer).toContainText('Hivemind will retry periodically.');
  await expect(drawer).toContainText('activeContext.md'); await expect(drawer).not.toContainText('different.md');
  await expect(drawer).not.toContainText('unrelated-latest');
  await expect(drawer.locator('[data-slot="banner"]')).toContainText('Failed attempts: 1');
  for (const [state, copy] of [['running', 'Hivemind is trying again now.'], ['paused', 'Automatic processing is paused.'], ['pending', 'We can’t confirm whether another try is planned.']]) {
    retained = { ...retained, error: 'projection_unavailable', diagnostic: projection.diagnostic,
      blocked: state === 'paused' ? 1 : 0, next_attempt_at: 0,
      files: [{ bank_path: 'activeContext.md', sha256: 'a'.repeat(64), state, job_status: state === 'running' ? 'running' : 'failed', job_history: 'matched', job_id: 'associated-retry' }] };
    await page.keyboard.press('Escape');
    await page.locator('#portalRefresh').click();
    await page.locator(`[data-activity-key="capture:archive:${captureId}"]`).getByRole('button', { name: /^Details/ }).click();
    await expect(drawer.locator('[data-slot="banner"]')).toContainText(copy);
    await expect(drawer.locator('[data-slot="banner"]')).not.toContainText(/inference|embedding/);
    await shot(page, info, `1416-ux2-activity-${state}`);
  }
  await expect(drawer.getByRole('button', { name: 'Indexing diagnostic' })).toBeVisible();
  await drawer.getByRole('button', { name: 'Indexing diagnostic' }).click();
  await expect(drawer).toContainText('Document embedding · activeContext.md');
  await expect(drawer).toContainText('embedding-502');
  // Accepted manual retry clears error before any source is verified.
  // Exercise the real existing confirmation/action path, then inspect fresh data.
  retained = { ...retained, error: 'inference_timeout', blocked: 1, failures: 4, pending_file_count: 2,
    files: ['activeContext.md', 'progress.md'].map(bank_path => ({ bank_path, sha256: 'a'.repeat(64), state: 'failed', job_status: 'failed', job_history: 'matched' })) };
  await page.keyboard.press('Escape'); await page.locator('#portalRefresh').click();
  await page.locator(`[data-activity-key="capture:archive:${captureId}"]`).getByRole('button', { name: /^Details/ }).click();
  await expect(drawer.locator('[data-slot="banner"]')).toContainText('Failed attempts: 4');
  await drawer.getByRole('button', { name: 'Retry capture…', exact: true }).click();
  const retryDialog = page.getByRole('dialog', { name: 'Retry retained capture', exact: true });
  await retryDialog.getByRole('button', { name: 'Confirm request', exact: true }).click();
  await expect.poll(() => observed.calls.filter(call => call.tool === 'mid_archive_retry').length).toBe(1);
  expect(observed.calls.find(call => call.tool === 'mid_archive_retry').arguments).toEqual({ space_id: 'billing-api', preimage_id: captureId });
  // The mock records dispatch while the confirmation is still busy.
  await expect(retryDialog).toHaveCount(0);
  await drawer.getByLabel('Close', { exact: true }).click();
  await expect(drawer).toHaveCount(0);
  await page.locator('#portalRefresh').click();
  await page.locator(`[data-activity-key="capture:archive:${captureId}"]`).getByRole('button', { name: /^Details/ }).click();
  await expect(drawer.locator('[data-slot="banner"]')).toContainText('Waiting for Hivemind to finish search preparation.');
  await expect(drawer.locator('[data-slot="banner"]')).toContainText('Failed attempts: 0');
  // The real summary has no capture identity or diagnostic after the reset.
  await page.keyboard.press('Escape');
  await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`);
  await expect(banner).toContainText('2 saved memories are waiting');
  await expect(banner).not.toContainText(/failure|again|another try|manager|Failed attempts/);
  await expect(page.locator('.hm-lmem').getByRole('button', { name: 'Indexing diagnostic' })).toHaveCount(0);
  await shot(page, info, '1416-r7-memory-after-accepted-retry');
  // #2699: pending work is followed in Activity; Long has no pending-work link.
  await expect(page.getByRole('link', { name: 'View pending work', exact: true })).toHaveCount(0);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/activity?family=pending`);
  await page.locator(`[data-activity-key="capture:archive:${captureId}"]`).getByRole('button', { name: /^Details/ }).click();
  await expect(drawer.locator('[data-slot="banner"]')).toContainText('Waiting for Hivemind to finish search preparation.');

  for (const [state, jobStatus, copy] of [['running', 'running', 'Hivemind is preparing this saved memory for search.'], ['verification_pending', 'succeeded', 'Waiting to verify that this saved memory is searchable.']]) {
    retained = { ...retained, error: null, diagnostic: state === 'verification_pending' ? null : retained.diagnostic, pending_file_count: 1,
      files: [{ bank_path: 'progress.md', sha256: 'a'.repeat(64), state, job_status: jobStatus, job_history: 'matched', job_id: 'retry-after-reset' }] };
    await page.keyboard.press('Escape'); await page.locator('#portalRefresh').click();
    await page.locator(`[data-activity-key="capture:archive:${captureId}"]`).getByRole('button', { name: /^Details/ }).click();
    await expect(drawer.locator('[data-slot="banner"]')).toContainText(copy);
    await expect(drawer.locator('[data-slot="banner"]')).toContainText('Failed attempts: 0');
    await expect(drawer.locator('section[aria-label="Retained capture files"] > ul')).not.toContainText('activeContext.md');
    await expect(drawer).not.toContainText('Indexing complete');
    await shot(page, info, `1416-r6-cleared-${state}`);
  }
  await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`);
  // Unknown technical details remain untrusted and never enter the banner, nor the diagnostic in Activity.
  projection = { ...projection, error: 'projection_unavailable', diagnostic: { phase: 'future', category: 'invalid_response', reason: 'reasoning_only', bank_path: '<img src=x>', correlation_id: 'PRIVATE PROVIDER TEXT', preimage_id: captureId } };
  retained = { ...retained, error: projection.error, diagnostic: projection.diagnostic };
  await page.locator('#portalRefresh').click();
  await expect(banner).toBeVisible();
  await expect(page.locator('.hm-lmem')).not.toContainText('PRIVATE PROVIDER TEXT');
  await expect(page.locator('.hm-lmem img')).toHaveCount(0);
  // An unidentified diagnostic names no capture, so the alert links nowhere; the capture stays in Activity.
  await expect(banner.getByRole('link', { name: 'View retry status', exact: true })).toHaveCount(0);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/activity?family=capture&capture=${encodeURIComponent(captureId)}`);
  await expect(drawer).toBeVisible();
  details = drawer;
  await expect(details).toContainText('The last indexing failure has no detailed diagnosis');
  expect(await rendered(details)).not.toContain('PRIVATE PROVIDER TEXT');
  await expect(details).not.toContainText('The model returned no usable answer');
  await expect(details.locator('img')).toHaveCount(0);
  expect(observed.errors).toEqual([]); expect(observed.unexpected).toEqual([]);
});

// #1871 visual gate: the status beside its content in both themes at the required renderings, with every state a
// reader can meet drawn from the real compiled product and synthetic data.
for (const rendering of RENDERINGS.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`status beside Documents and the Memory Vault ${rendering.name} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
    const captureId = 'billing-api/2026-10-27T09-21-43-' + 'a'.repeat(32);
    const issue = { readable: true, pending: 1, error: 'projection_unavailable', blocked: 0, failures: 3, next_attempt_at: Date.now() / 1000 + 1800,
      diagnostic: { phase: 'indexing', category: 'rate_limited', bank_path: 'activeContext.md', correlation_id: 'corr-1871', preimage_id: 'billing-api/2026-10-27T09-21-43-' + 'a'.repeat(32) } };
    const s = await open(page, '/documents', { handlers: { ...statusHandler({ mid_archive_projection: issue }),
      long_pending_list: async () => ({ status: 'ok', read_at: new Date().toISOString(), automation: { archive_enabled: true },
        captures: [{ ...issue, preimage_id: captureId, created_at: '2026-10-27T08:21:43Z', archive: true, pending_file_count: 1,
          files: [{ bank_path: 'activeContext.md', sha256: 'a'.repeat(64), state: 'running', job_status: 'running', job_history: 'matched', job_id: 'associated-retry' }] }],
        count: 1, capture_count: 1, file_count: 1, limit: 25, offset: 0, partial: false, has_more: false }),
    } });
    const status = page.locator('[data-lstat="documents"]');
    await expect(status).toContainText('Connected and reachable');
    expect((await spaceContrast(page, '[data-lstat="documents"]')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '[data-lstat="documents"] :is(button, a)')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await shot(page, info, `1871-documents-${rendering.name}-${theme}`);
    const diagnostics = await openDiagnostics(page, status);
    await expect(diagnostics.getByText('Entities by type')).toBeVisible();
    // #2031: Diagnostics headings are DS sub-headings, not body text.
    for (const name of ['Entities by type', 'Derived watermark']) {
      const type = await headingType(diagnostics.getByRole('heading', { name, exact: true }));
      expect(type, name).toMatchObject(subHeading(type));
    }
    // Audit the settled dialog paint; an opacity fade is not its final contrast.
    await diagnostics.evaluate(root => Promise.all(root.getAnimations({ subtree: true }).filter(a => a.effect.getComputedTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))));
    // The fade may not have started when its animations were listed: wait for the opaque dialog itself.
    await expect.poll(() => diagnostics.evaluate(root => {
      let opacity = 1;
      for (let node = root; node; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity);
      return opacity;
    })).toBe(1);
    expect((await spaceContrast(page, '[role="dialog"]')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
    await shot(page, info, `1871-documents-${rendering.name}-${theme}-diagnostics`);
    await page.keyboard.press('Escape');
    await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`);
    // #2699: on Long the capture problem is an alert above the archives; the details and the diagnostic are in Activity.
    const capture = page.locator('.hm-lmem-body > .hm-lstat');
    await expect(capture.locator('[data-slot="banner"]')).toContainText('Your saved files are unchanged.');
    await expect(capture.locator('[data-slot="banner"]')).not.toContainText(/inference|embedding/);
    await expect(page.locator('[data-lstat="capture"], [data-lstat-pending]')).toHaveCount(0);
    await expect(page.locator('.hm-lmem')).not.toContainText('corr-1871');
    await expect(page.locator('.hm-lmem').getByRole('button', { name: /^(Capture details|Indexing diagnostic)$/ })).toHaveCount(0);
    await capture.evaluate(root => Promise.all(root.getAnimations({ subtree: true }).map(a => a.finished.catch(() => {}))));
    expect((await spaceContrast(page, '.hm-lmem-body')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '.hm-lmem-body :is(button, a)')).toEqual([]);
    expect(await smallTouchTargets(page, '[data-lstat="send"] button')).toEqual([]);
    expect((await spaceContrast(page, '[data-lstat="send"]')).failures).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await shot(page, info, `1871-vault-${rendering.name}-${theme}`);
    await capture.getByRole('link', { name: 'View retry status', exact: true }).click();
    const rateLimited = page.getByRole('dialog', { name: 'Retained capture', exact: true });
    await rateLimited.getByRole('button', { name: 'Indexing diagnostic' }).click();
    await expect(rateLimited).toContainText('corr-1871');
    await expect(rateLimited.getByText('The inference service is limiting requests.', { exact: true })).toBeVisible();
    await page.keyboard.press('Escape');
    await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`);
    await expect(capture.locator('[data-slot="banner"]')).toBeVisible();
    Object.assign(issue, { error: 'projection_unavailable', diagnostic: { phase: 'embedding', category: 'timeout',
      bank_path: 'activeContext.md', correlation_id: 'embedding-502', preimage_id: 'billing-api/2026-10-27T09-21-43-' + 'a'.repeat(32) } });
    await page.locator('#portalRefresh').click();
    await expect(capture.locator('[data-slot="banner"]')).toContainText('Hivemind will retry periodically. You don’t need to do anything.');
    await expect(capture).not.toContainText('Indexing is paused');
    await expect(page.locator('.hm-lmem')).not.toContainText('embedding-502');
    await capture.evaluate(root => Promise.all(root.getAnimations({ subtree: true }).map(a => a.finished.catch(() => {}))));
    expect((await spaceContrast(page, '.hm-lmem-body')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '.hm-lmem-body :is(button, a)')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await shot(page, info, `1416-embedding-${rendering.name}-${theme}`);
    await compareDashboardDesignSystem(page, `1416-embedding-${rendering.name}-${theme}`, null,
      { scope: '.hm-lmem .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
    await capture.getByRole('link', { name: 'View retry status', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Retained capture', exact: true });
    await expect(drawer).toBeVisible();
    await expect(drawer.locator('[data-slot="banner"]')).toContainText('Hivemind is trying again now. You don’t need to do anything.');
    await expect(drawer.locator('[data-slot="banner"]')).not.toContainText(/inference|embedding/);
    await drawer.getByRole('button', { name: 'Indexing diagnostic' }).click();
    await expect(drawer).toContainText('Document embedding · activeContext.md');
    await expect(drawer).toContainText('The inference request timed out.');
    await expect(drawer.getByText('embedding-502', { exact: true })).toBeVisible();
    await drawer.evaluate(root => Promise.all(root.getAnimations({ subtree: true }).map(a => a.finished.catch(() => {}))));
    expect((await spaceContrast(page, '[role="dialog"]')).failures).toEqual([]);
    // The DS drawer scrolls beneath a fixed footer. Prove each control after
    // bringing it into the reading viewport, rather than hit-testing a clipped
    // control through that footer.
    for (const control of await drawer.locator('button:visible, a:visible').all()) {
      await control.evaluate(node => { node.scrollIntoView({ block: 'center', behavior: 'instant' }); node.setAttribute('data-ux2-hit-target', ''); });
      expect(await smallTouchTargets(page, '[data-ux2-hit-target]')).toEqual([]);
      await control.evaluate(node => node.removeAttribute('data-ux2-hit-target'));
    }
    await drawer.locator('[data-slot="banner"]').scrollIntoViewIfNeeded();
    expect(await drawer.evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
    await shot(page, info, `1416-ux2-activity-${rendering.name}-${theme}`);
    await compareDashboardDesignSystem(page, `1416-ux2-activity-${rendering.name}-${theme}`, null,
      { scope: '[role="dialog"] .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
    await page.keyboard.press('Escape');
    Object.assign(issue, { pending: 3, error: null, diagnostic: null, failures: 0, next_attempt_at: 0 });
    await page.goto(`${ORIGIN}/#/spaces/billing-api/memory/long`);
    await page.locator('#portalRefresh').click();
    await expect(capture.locator('[data-slot="banner"]')).toContainText('3 saved memories are waiting');
    await expect(capture.locator('[data-slot="banner"]')).not.toContainText(/failure|again|another try|manager/);
    await expect(page.locator('.hm-lmem').getByRole('button', { name: 'Indexing diagnostic' })).toHaveCount(0);
    expect((await spaceContrast(page, '.hm-lmem-body')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '.hm-lmem-body :is(button, a)')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await shot(page, info, `1416-r7-pending-${rendering.name}-${theme}`);
    await compareDashboardDesignSystem(page, `1416-r7-pending-${rendering.name}-${theme}`, null,
      { scope: '.hm-lmem .hm-coss', minimum: 5, screen: 'space', outputDir: QA && path.join(QA, 'catalogue') });
    // #2029: same layout/action, new bounded extraction rejection explanation.
    Object.assign(issue, { pending: 1, error: 'invalid_output', blocked: 1, next_attempt_at: null,
      diagnostic: { phase: 'extraction', reason: 'unresolved_relation_endpoints', preimage_id: captureId } });
    await page.locator('#portalRefresh').click();
    await expect(capture).toContainText('Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.');
    await expect(capture.locator('[data-slot="banner"]').getByText('Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.', { exact: true })).toBeVisible();
    expect(await capture.locator('[data-slot="banner"]').getByText('Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.', { exact: true }).evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
    await capture.evaluate(root => Promise.all(root.getAnimations({ subtree: true }).map(a => a.finished.catch(() => {}))));
    await expect(capture).not.toContainText('Relation endpoints');
    await expect(capture.locator('[data-slot="banner"]')).toContainText('Automatic processing is paused. Ask a space manager to check the details and request another try.');
    await expect(capture.locator('[data-slot="banner"]').getByRole('link', { name: 'View retry status', exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: 'View pending work', exact: true })).toHaveCount(0);
    expect((await spaceContrast(page, '.hm-lmem-body')).failures).toEqual([]);
    expect(await smallTouchTargets(page, '.hm-lmem-body :is(button, a)')).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    await compareDashboardDesignSystem(page, `2029-refusal-${rendering.name}-${theme}`, null,
      { scope: '.hm-lmem .hm-coss', minimum: 5, screen: 'space' });
    await shot(page, info, `2029-refusal-${rendering.name}-${theme}`);
    expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
  });
}

for (const rendering of RENDERINGS.filter(r => ['desktop-1440', 'mobile-390'].includes(r.name))) {
  test(`an unbound space keeps its capture alert and never echoes an unknown error ${rendering.name}`, async ({ page }, info) => {
    await page.setViewportSize(rendering);
    const unbound = { status: 'ok', connected: false, embedded: true, bound: false, mid_automation: { compaction_enabled: true, archive_enabled: false },
      mid_archive_projection: { pending: 3, oldest_at: '2026-09-24T08:00:00Z', error: '<img src=x onerror="window.__visualQaXss=1">' } };
    const s = await open(page, '/memory/long', { handlers: { graph_status: async a => (a.archive ? { status: 'ok', archive: true, connected: false, reachable: false } : unbound) } });
    // #2699: Long keeps the capture problem as an alert; the transfer setting and the backlog figure are not on this tab.
    const capture = page.locator('.hm-lmem-body > .hm-lstat');
    await expect(page.getByRole('heading', { name: 'No long-memory graph yet' })).toBeVisible();
    await expect(capture.locator('[data-slot="banner"]').getByText('The last indexing failure has no detailed diagnosis.', { exact: false })).toBeVisible();
    await expect(page.locator('[data-lstat="capture"], [data-lstat-pending]')).toHaveCount(0);
    await expect(page.locator('.hm-lmem')).not.toContainText('Disabled by configuration');
    await expect(page.locator('.hm-lmem')).not.toContainText('A zero backlog does not mean every current MID file is indexed.');
    // An unrecognized projection error is never echoed, even as text: the closed-list diagnosis falls back to generic copy.
    await expect(page.locator('.hm-lmem')).not.toContainText('<img src=x');
    await expect(page.locator('.hm-lmem img')).toHaveCount(0);
    expect(await page.evaluate(() => window.__visualQaXss)).toBeUndefined();
    expect(await capture.evaluate(el => el.scrollWidth > el.clientWidth + 1)).toBe(false);
    expect(s.errors).toEqual([]);
    await shot(page, info, `1871-unbound-capture-${rendering.name}`);
  });
}

// #1871 R2: the manual "send the current bank files to LONG" of the retired status page keeps a destination beside the
// Memory Vault, whatever the automatic transfer says. Permission and partial-result guards apply, and nothing is
// sent before the confirmation.
for (const transfer of [true, false]) {
  test(`manual send to LONG stays available beside the Vault with automatic transfer ${transfer ? 'on' : 'off'}`, async ({ page }) => {
    const s = await open(page, '/memory/long', { handlers: statusHandler({ mid_automation: { compaction_enabled: true, archive_enabled: transfer } }) });
    await openManualTransfer(page);
    const send = page.getByRole('button', { name: 'Send MID files to LONG…' });
    await expect(send).toBeEnabled();
    await send.click();
    const dialog = page.getByRole('dialog', { name: 'Send bank to LONG' });
    await expect(dialog).toContainText('Automatic transfer remains unchanged.');
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    expect(s.calls.filter(c => c.tool === 'long_push')).toHaveLength(0);
    await send.click();
    await dialog.getByRole('button', { name: 'Confirm request' }).click();
    await expect(page.locator('[data-lstat="send"]')).toContainText('Request acknowledged');
    await expect(page.locator('[data-lstat="send"]')).toContainText('acknowledgement does not mean processing succeeded');
    expect(s.calls.filter(c => c.tool === 'long_push')).toHaveLength(1);
    await expect(send).toHaveCount(0);   // one request per view: the action is consumed, never replayed
    expect(s.errors).toEqual([]);
  });
}

test('a partial manual send is not presented as success, and a read-only session has no send', async ({ page }) => {
  const s = await open(page, '/memory/long', { handlers: { ...statusHandler(), long_push: async () => ({ status: 'ok', errors: 2 }) } });
  await openManualTransfer(page);
  await page.getByRole('button', { name: 'Send MID files to LONG…' }).click();
  await page.getByRole('dialog', { name: 'Send bank to LONG' }).getByRole('button', { name: 'Confirm request' }).click();
  await expect(page.locator('[data-lstat="send"]')).toContainText('Some files were not confirmed');
  await expect(page.locator('[data-lstat="send"]')).toContainText('2 processing errors reported.');
  expect(s.errors).toEqual([]);
});

test('a read-only session has no manual send to LONG', async ({ page }) => {
  await open(page, '/memory/long', { permissions: ['read'], handlers: statusHandler() });
  await expect(page.locator('.hm-lmem > .hm-archive-shelf')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Send MID files to LONG…' })).toHaveCount(0);
  await expect(page.locator('[data-lstat="send"]')).toHaveCount(0);
});


test('1872 an inspector gesture cannot restart an in-flight refresh and explicit refresh honors revoked access', async ({ page }, info) => {
  const s = await open(page, '/activity?source=documents&family=indexing', { handlers: {
    long_ingest_list: async args => ({ status: 'ok', jobs: [{ job_id: 'observed', source_path: 'waiting.md', status: args.status || 'failed' }], count: 1, total: 1, offset: 0 }),
  } });
  const details = page.getByRole('button', { name: 'Details waiting.md', exact: true }).last();
  await expect(details).toBeEnabled();
  const reads = s.calls.filter(c => c.tool === 'long_ingest_list').length;
  const release = s.hold('long_ingest_list');
  await page.locator('#portalRefresh').click();
  await expect(details).toBeDisabled();
  await expect.poll(() => s.calls.filter(c => c.tool === 'long_ingest_list').length).toBe(reads + 4);
  const count = s.calls.length;
  await details.dispatchEvent('click');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(s.calls).toHaveLength(count);
  release();
  await expect(details).toBeEnabled();
  await details.click();
  const inspector = page.getByRole('dialog', { name: 'Indexing', exact: true });
  await expect(inspector).toContainText('waiting.md');
  s.responses.space_info = { status: 'error', message: 'Access denied to space billing-api' };
  const jobReads = s.calls.filter(c => c.tool === 'long_ingest_status').length;
  const metadataReads = s.calls.filter(c => c.tool === 'space_info').length;
  await inspector.getByRole('button', { name: 'Refresh operation', exact: true }).click();
  await expect(inspector).toHaveCount(0);
  const frame = page.locator('[data-space-base]');
  await expect(frame).toHaveAttribute('data-read-status', 'unauthorized');
  await expect(frame.getByText('Space access unavailable', { exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Space activity', exact: true })).toHaveCount(0);
  await expect(frame).not.toContainText('waiting.md');
  expect(s.calls.filter(c => c.tool === 'space_info')).toHaveLength(metadataReads + 1);
  expect(s.calls.filter(c => c.tool === 'long_ingest_status')).toHaveLength(jobReads);
  await capture(page, info, '1896-inspector-access-revoked');
  expect(s.errors).toEqual([]); expect(s.unexpected).toEqual([]);
});

const accessId = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const accessSession = accessId(11);
const incarnation = '2026-09-01T10:00:00.000000Z';
const accessKinds = [
  { kind: 'agent', id: accessId(12), name: 'Research assistant', revision: 1, inherited_level: 'read' },
  { kind: 'user', id: accessId(13), name: 'Camille Durand', inherited_level: 'read' },
  { kind: 'group', id: accessId(14), name: 'Research team', inherited_level: null },
];

// #3140: a user who never signed in (status pending) but holds access; not searchable.
const latentUser = { kind: 'user', id: accessId(15), name: 'Dominique Martin', status: 'pending', inherited_level: null };

// #3140: `latent` holds extra users who never signed in (status pending) but hold access; they are not searchable,
// and like the server their direct grant may only be reduced or removed.
async function browserSpaceAccess(page, theme, direct = new Map(), latent = []) {
  const s = await serveSpace(page, { origin: ORIGIN, kind: 'common', handlers: {}, entry: 'admin-react.html' });
  // #2124: `agents` are the account's agents the view offers; `refuse` holds recipient IDs whose grant is refused.
  // `stepUp` holds recipient IDs whose next grant first needs an identity confirmation. #3124: `rateLimit` holds recipient
  // IDs whose grant the edge answers with an empty 429.
  const browser = { requests: [], reads: 0, levels: ['read', 'write', 'manage'], fail: false, agents: [accessKinds[0]], refuse: new Set(), stepUp: new Set(), rateLimit: new Set(), queries: [],
    // #2312: `searchGate` holds a directory search until it resolves; `hasMore` marks a search as cut at 20 matches.
    searchGate: null, hasMore: false,
    // #2317: `actionGate` holds every grant write until it resolves, so a test can act while a request is in flight.
    actionGate: null };
  s.handlers.space_info = async a => ({ status: 'ok', space_id: a.space_id, kind: s.kind, owner: 'Research',
    description: 'Billing service shared memory', created_at: incarnation, session_actions: browser.levels,
    live: { notes_count: 4 }, bank: { files_count: 3 }, hive_status_label: 'local_only' });
  await page.context().addCookies([{ name: '__Host-hivemind_csrf', value: 'access-csrf', url: ORIGIN, secure: true }]);
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const req = route.request();
    const endpoint = new URL(req.url()).pathname.split('/browser/')[1];
    if (endpoint === 'session') return route.fulfill({ json: { user_id: accessId(1), session_id: accessSession,
      tenant_id: accessId(2), tenant_name: 'Research', email: 'owner@example.org', permissions: ['read'], email_authority: 'local',
      expires_at_utc: '2099-12-31T00:00:00Z' } });
    if (endpoint === 'providers') return route.fulfill({ json: { providers: [] } });
    if (endpoint === 'access/space' || endpoint === 'access/actions') {
      const body = req.postDataJSON(), input = endpoint === 'access/space' ? body : body.request;
      expect(req.headers()['x-hivemind-csrf']).toBe('access-csrf');
      expect(input.session_id).toBe(accessSession);
      expect(input.space_id).toBe(s.spaceId);
      if (s.kind === 'personal') return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      if (endpoint === 'access/space') {
        browser.reads += 1;
        if (browser.fail) return route.fulfill({ status: 503, json: { error: 'control_state' } });
        if (input.query) browser.queries.push(input.query);
        if (input.query && browser.searchGate) await browser.searchGate;
        if (input.query) return route.fulfill({ json: { recipients: accessKinds.filter(row =>
          row.kind !== 'agent' && row.name.toLowerCase().includes(input.query.toLowerCase())), has_more: browser.hasMore } });
        const can_share = browser.levels.includes('manage');
        const recipients = [...browser.agents, ...accessKinds.filter(row => row.kind !== 'agent'), ...latent];
        return route.fulfill({ json: { space_id: s.spaceId, incarnation, can_share, levels: browser.levels, own_level: browser.levels.at(-1),
          agents: browser.agents.filter(row => !direct.has(row.id)),
          rows: recipients.filter(row => (can_share || row.kind === 'agent') && (direct.has(row.id) || row.inherited_level)).map(row => ({
            ...row, status: row.status ?? 'active', direct_level: direct.get(row.id) ?? null, effective_level: direct.get(row.id) ?? row.inherited_level,
            editable: true, can_reduce: true,
          })),
        } });
      }
      browser.requests.push(body);
      if (browser.actionGate) await browser.actionGate;
      expect(body.route).toBe('space.access-grant');
      if (browser.stepUp.delete(input.recipient_id)) return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
      if (browser.rateLimit.has(input.recipient_id)) return route.fulfill({ status: 429, body: '' });
      expect(input.space_incarnation).toBe(incarnation);
      const rank = level => browser.levels.indexOf(level);
      const raisesLatent = latent.some(row => row.id === input.recipient_id)
        && (!input.previous_level || input.level && rank(input.level) > rank(input.previous_level));
      if (![...browser.agents, ...accessKinds, ...latent].some(row => row.kind === input.recipient_kind && row.id === input.recipient_id)
          || input.level && !browser.levels.includes(input.level) || browser.refuse.has(input.recipient_id) || raisesLatent) {
        return route.fulfill({ status: 403, json: { error: 'control_authority' } });
      }
      expect(direct.get(input.recipient_id) ?? null).toBe(input.previous_level);
      if (input.level) direct.set(input.recipient_id, input.level);
      else direct.delete(input.recipient_id);
      return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
    }
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  await page.goto(`${ORIGIN}/#/spaces/billing-api/access`);
  await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
  return { browser, s };
}

// #2124: "Add space access" has one "Recipient" search box; each result names its type ("Your agent", "User", "Group").
// #2312: a result is chosen with the DS Button on its row ("Select"), named with the recipient and its type; the box
// keeps focus once a recipient is picked.
const recipientType = { agent: 'Your agent', user: 'User', group: 'Group' };
// A search box while nothing is picked, a text box showing the picked recipient afterwards.
const recipientBox = dialog => dialog.getByRole('searchbox', { name: 'Recipient', exact: true })
  .or(dialog.getByRole('textbox', { name: 'Recipient', exact: true }));
const recipientResults = dialog => dialog.getByRole('list', { name: 'Recipients', exact: true });
async function pickRecipient(dialog, text, row) {
  const box = recipientBox(dialog);
  await box.fill(text);
  await recipientResults(dialog).getByRole('button', { name: `Select ${row.name}, ${recipientType[row.kind]}`, exact: true }).click();
  await expect(box).toHaveValue(row.name);
  await expect(box).toHaveAccessibleDescription(recipientType[row.kind]);
  await expect(box).toBeFocused();
}

// #2310: each grants row shows its recipient's type in a DS Badge beside the name (no kind in secondary text), and the
// Actions buttons are named "<name> (<type>)", with an identifier only when another row has the same name and type.
// The rows are grouped by type (2026-11-28): one titled section and table per type, "Your agents", "Users", then
// "Groups", and no section for a type without a row. `rows` is given in that displayed order.
const grantGroups = { agent: 'Your agents', user: 'Users', group: 'Groups' };
async function expectRecipientKinds(access, rows, actions) {
  const table = access.getByRole('region', { name: 'Space access grants' });
  await expect(table.locator('tbody tr')).toHaveCount(rows.length);
  const titles = [...new Set(rows.map(row => grantGroups[row.kind]))];
  await expect(table.getByRole('heading', { level: 3 })).toHaveText(titles);
  await expect(table.getByRole('table')).toHaveCount(titles.length);
  for (const title of titles) {
    await expect(table.getByRole('region', { name: title, exact: true }).getByRole('table', { name: title, exact: true }).locator('tbody tr'))
      .toHaveCount(rows.filter(row => grantGroups[row.kind] === title).length);
  }
  expect(await table.locator('tbody tr').evaluateAll(nodes => nodes.map(node => node.closest('table').getAttribute('aria-label'))))
    .toEqual(rows.map(row => grantGroups[row.kind]));
  const cells = await table.locator('tbody tr td:first-child').evaluateAll(nodes => nodes.map(node => ({
    badges: [...node.querySelectorAll('[data-slot="badge"]')].map(badge => badge.textContent.trim()),
    small: node.querySelectorAll('small').length, text: node.textContent.trim() })));
  expect(cells.map(cell => cell.badges)).toEqual(rows.map(row => [recipientType[row.kind]]));
  // #3140: a pending user's status Lozenge follows its type Badge.
  expect(cells.map(cell => cell.text)).toEqual(rows.map(row => `${row.name}${recipientType[row.kind]}${row.status === 'pending' ? 'Pending · never signed in' : ''}`));
  expect(cells.every(cell => cell.small === 0)).toBe(true);
  const names = await table.getByRole('button', { name: /^Actions for / }).evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')));
  expect(names).toEqual(actions.map(name => `Actions for ${name}`));
}

// #2315: a write's success is a DS Banner with the success status, announced as a status, carrying today's text; it
// never takes focus.
async function expectSuccessBanner(page, text) {
  const access = page.locator('[data-space-access="common"]');
  const banner = access.locator('[data-slot="banner"][data-status="success"]');
  await expect(banner).toHaveCount(1);
  await expect(banner).toHaveAttribute('role', 'status');
  await expect(banner).toHaveText(text);
  await expect(access.locator('p[role="status"]')).toHaveCount(0);
  expect(await page.evaluate(() => !!document.activeElement?.closest('[data-slot="banner"]'))).toBe(false);
}

// #2315: each element matching `locator` computes the same style as the design-system tokens named in `tokens`
// ({ cssProperty: '--hm-token' }), compared with a probe styled from the tokens, not with literal values.
async function expectTokens(locator, tokens) {
  const rows = await locator.evaluateAll((nodes, wanted) => nodes.map(node => {
    const probe = document.createElement('span');
    for (const [property, variable] of Object.entries(wanted)) probe.style[property] = `var(${variable})`;
    node.parentElement.appendChild(probe);
    const actual = getComputedStyle(node), expected = getComputedStyle(probe);
    const out = Object.fromEntries(Object.keys(wanted).map(property => [property, [actual[property], expected[property]]]));
    probe.remove();
    return { text: node.textContent, out };
  }), tokens);
  expect(rows.length).toBeGreaterThan(0);
  for (const row of rows) for (const [property, [actual, expected]] of Object.entries(row.out)) expect(actual, `${row.text}: ${property}`).toBe(expected);
}
const codeTokens = { fontFamily: '--hm-font-code-family', fontSize: '--hm-font-code-size', fontWeight: '--hm-font-code-weight',
  lineHeight: '--hm-font-code-line-height', letterSpacing: '--hm-font-code-letter-spacing' };
const metadataTokens = { fontFamily: '--hm-font-body-small-family', fontSize: '--hm-font-body-small-size', fontWeight: '--hm-font-body-small-weight',
  lineHeight: '--hm-font-body-small-line-height', letterSpacing: '--hm-font-body-small-letter-spacing', color: '--hm-color-text-subtle' };

// #2317: the privilege offers three options at most, so it is the DS RadioGroup (doc "RadioGroup and Radio": two to
// about six visible options), never a Select and its popup.
async function chooseAccess(page, dialog, label, option) {
  await dialog.getByRole('radiogroup', { name: label, exact: true }).getByRole('radio', { name: option, exact: typeof option === 'string' }).click();
}
// The privilege group shows `options` in this order, `checked` selected (none when null), and no combobox, listbox or option.
async function expectPrivilege(page, dialog, options, checked) {
  const group = dialog.getByRole('radiogroup', { name: 'Privilege', exact: true });
  await expect(group.locator('[data-slot="radio"]')).toHaveCount(options.length);
  await expect(group.locator('label')).toHaveText(options);
  for (const name of options) {
    const radio = group.getByRole('radio', { name, exact: true });
    if (name === checked) await expect(radio).toBeChecked(); else await expect(radio).not.toBeChecked();
  }
  await expect(dialog.getByRole('combobox')).toHaveCount(0);
  await expect(page.locator('[role="listbox"], [role="option"]')).toHaveCount(0);
  return group;
}

test('ordinary Access grants all recipients, checks the ceiling and revokes only direct access (#2124)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  const table = page.getByRole('region', { name: 'Space access grants' });
  const agent = table.getByRole('row', { name: /Research assistant/ });
  await expect(agent).toContainText('Inherited: Read');

  for (const [index, row] of accessKinds.entries()) {
    await page.getByRole('button', { name: 'Add access', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Add space access' });
    // An agent of the account is listed as soon as the box has focus; a user or group is found by name.
    await pickRecipient(dialog, row.kind === 'agent' ? '' : row.name, row);
    const label = ['Read', 'Read + write', 'Manage'][index];
    await chooseAccess(page, dialog, 'Privilege', label);
    await dialog.getByRole('button', { name: 'Grant access', exact: true }).click();
    await expect(table.getByRole('row', { name: new RegExp(row.name) })).toContainText(`Direct grant: ${label}`);
    await expectSuccessBanner(page, 'Direct grant saved.');
    expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: row.kind, recipient_id: row.id,
      previous_level: null, expected_revision: row.revision ?? null, level: ['read', 'write', 'manage'][index] });
  }
  const action = item => async () => {
    await agent.getByRole('button', { name: /Actions for Research assistant/ }).click();
    await page.getByRole('menuitem', { name: item, exact: true }).click();
  };
  await action('Change access…')();
  const edit = page.getByRole('dialog', { name: 'Change space access' });
  // #2319: the current level is one of the radios, checked on opening; Save waits for another level. Granting Manage to
  // an agent shows the Manage notice, as in "Add space access".
  await expectPrivilege(page, edit, ['Read', 'Read + write', 'Manage'], 'Read');
  await expect(edit.getByRole('button', { name: 'Save access' })).toBeDisabled();
  await chooseAccess(page, edit, 'Privilege', 'Manage');
  await expect(edit.getByText('Manage lets an agent administer a space')).toBeVisible();
  await chooseAccess(page, edit, 'Privilege', 'Read + write');
  await expect(edit.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  await edit.getByRole('button', { name: 'Save access' }).click();
  await expect(agent).toContainText('Direct grant: Read + write');
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'agent', recipient_id: accessKinds[0].id,
    previous_level: 'read', level: 'write' });

  browser.levels = ['read', 'write'];
  // Submit directly as a stale/forged client with a fresh request ID. The
  // compiled client oracle is the displayed ceiling. The ASGI test proves
  // the same refusal with the real relational transaction.
  const refused = await page.evaluate(async body => (await fetch('/api/auth17/browser/access/actions', {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': 'access-csrf' },
    body: JSON.stringify(body),
  })).status, { ...browser.requests.at(-1), parent_request_id: accessId(17),
    request: { ...browser.requests.at(-1).request, previous_level: 'write', level: 'manage' } });
  expect(refused).toBe(403);
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await expect(table.getByRole('row', { name: /Camille Durand/ })).toHaveCount(0);
  await action('Change access…')();
  // #2319: only Read remains below the caller's ceiling; with the current Read + write it is still a two-radio group,
  // never a one-radio group, and nothing is sent while the current level stays checked.
  const sent = browser.requests.length;
  await expectPrivilege(page, edit, ['Read', 'Read + write'], 'Read + write');
  await expect(edit.getByRole('button', { name: 'Save access' })).toBeDisabled();
  await edit.getByRole('button', { name: 'Save access' }).click({ force: true });
  expect(browser.requests.length).toBe(sent);
  await page.keyboard.press('Escape');
  await expect(edit).toHaveCount(0);

  await action('Remove grant…')();
  const remove = page.getByRole('alertdialog', { name: 'Remove the direct grant for Research assistant?', exact: true });
  await expect(remove).toContainText('Inherited access can remain.');
  await remove.getByRole('button', { name: 'Remove grant', exact: true }).click();
  await expect(agent).toContainText('No direct grant');
  await expectSuccessBanner(page, 'Direct grant removed.');
  await expect(agent).toContainText('Inherited: Read');
  expect(browser.requests.at(-1).request).toMatchObject({ previous_level: 'write', level: null });

  browser.fail = true;
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await expect(page.getByText('Space access unavailable', { exact: true })).toBeVisible();
  await expect(table).toHaveCount(0);
  browser.fail = false;
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await expect(agent).toContainText('Inherited: Read');

  s.kind = 'personal';
  await page.locator('#portalRefresh').click();
  await expect(page.getByRole('heading', { name: 'This personal space is private' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Add access' })).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
  for (const theme of ['light', 'dark']) {
    test(`ordinary Access matches the Portal reference at ${viewport.width}px in ${theme} (#2124)`, async ({ page }, info) => {
      await page.setViewportSize(viewport);
      // #3140: a user who never signed in and holds a direct grant is one more row, with its pending Lozenge.
      const { browser, s } = await browserSpaceAccess(page, theme, new Map([[accessKinds[1].id, 'write'], [accessKinds[2].id, 'manage'], [latentUser.id, 'read']]), [latentUser]);
      const access = page.locator('[data-space-access="common"]');
      await expect(access.getByRole('region', { name: 'Space access grants' })).toContainText('Direct grant: Manage');
      // #2310: the recipient's type is a DS Badge beside the name, as in the Add dialog results, not secondary text;
      // each row's Actions name carries no identifier when no other row has the same name and type.
      await expectRecipientKinds(access, [accessKinds[0], accessKinds[1], latentUser, accessKinds[2]], ['Camille Durand (User)', 'Dominique Martin (User)', 'Research team (Group)']);
      // #2315: the grant detail under the privilege Badge is metadata: font.body.small and color.text.subtle, from the
      // screen's own stylesheet rather than Users & Groups' list rule.
      const detail = access.locator('.hm-space-access-detail');
      await expect(detail).toHaveText(['No direct grant', 'Inherited: Read', 'Direct grant: Read + write', 'Inherited: Read', 'Direct grant: Read', 'Direct grant: Manage']);
      await expectTokens(detail, metadataTokens);
      expect(await access.locator('.hm-identity-list').count()).toBe(0);
      if (viewport.width === 390) {
        const title = await access.getByRole('heading', { name: 'Space access' }).boundingBox();
        const action = await access.getByRole('button', { name: 'Add access', exact: true }).boundingBox();
        expect(title.width).toBeGreaterThan(200);
        expect(action.y).toBeGreaterThan(title.y + title.height);
      }
      expect((await spaceContrast(page, '[data-space-access="common"]')).failures).toEqual([]);
      expect(await smallTouchTargets(page, '[data-space-access="common"] button', { chrome: true })).toEqual([]);
      await compareDashboardDesignSystem(page, `space-access-${viewport.width}-${theme}`, null,
        { scope: '[data-space-access="common"] *', minimum: 15, screen: 'space-access' });
      await capture(page, info, `2124-access-${viewport.width}-${theme}`);
      await access.getByRole('button', { name: 'Add access', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Add space access' });
      await expect(dialog.getByRole('button', { name: 'Grant access' })).toBeDisabled();
      await expect.poll(() => dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
      // #2312: each result's DS "Select" Button keeps a 44px pointer region.
      await expect(recipientResults(dialog).getByRole('button', { name: 'Select Research assistant, Your agent', exact: true })).toBeVisible();
      expect(await smallTouchTargets(page, '[role="dialog"] ul[aria-label="Recipients"] button')).toEqual([]);
      await capture(page, info, `2124-access-dialog-${viewport.width}-${theme}`);
      // #2317: the three form dialogs, with the privilege RadioGroup and the DialogClose Cancel, match the catalogue.
      await compareDashboardDesignSystem(page, `space-access-add-${viewport.width}-${theme}`, null,
        { scope: '[role="dialog"] *', minimum: 15, screen: 'space-access' });
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
      await expect(access.getByRole('button', { name: 'Add access', exact: true })).toBeFocused();
      await access.getByRole('button', { name: 'Actions for Camille Durand (User)', exact: true }).click();
      await page.getByRole('menuitem', { name: 'Change access…', exact: true }).click();
      const edit = page.getByRole('dialog', { name: 'Change space access' });
      await expectPrivilege(page, edit, ['Read', 'Read + write', 'Manage'], 'Read + write');
      await compareDashboardDesignSystem(page, `space-access-change-${viewport.width}-${theme}`, null,
        { scope: '[role="dialog"] *', minimum: 10, screen: 'space-access' });
      await capture(page, info, `2317-access-change-${viewport.width}-${theme}`);
      await edit.getByRole('button', { name: 'Cancel', exact: true }).click();
      await expect(edit).toHaveCount(0);
      browser.agents = manyAgents;
      await access.getByRole('button', { name: 'Refresh access' }).click();
      await access.getByRole('button', { name: 'Add all my agents', exact: true }).click();
      const all = page.getByRole('dialog', { name: 'Add all my agents' });
      await expectPrivilege(page, all, ['Read', 'Read + write', 'Same as my account (Manage)'], 'Same as my account (Manage)');
      await compareDashboardDesignSystem(page, `space-access-all-${viewport.width}-${theme}`, null,
        { scope: '[role="dialog"] *', minimum: 15, screen: 'space-access' });
      await capture(page, info, `2317-access-all-${viewport.width}-${theme}`);
      expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
      await all.getByRole('button', { name: 'Cancel', exact: true }).click();
      await expect(all).toHaveCount(0);
      expect(s.errors).toEqual([]);
    });
  }
}

// #2124 "same as my account" and the single search box: an agent of the account defaults to the caller's own level on
// the space, named as such; lower levels stay selectable and users and groups keep Read. The privilege follows the kind
// picked in the one "Recipient" box, whose results name their type. With a single agent, "Add access" is enough.
// #2312: the box is a DS search Input in its Field and InputGroup, with no hand-built combobox, listbox or option and no
// arrow-key handling; each result is a row of a plain list chosen with its DS Button, reached with Tab and pressed
// with Enter.
test('an agent of the account defaults to the caller’s own level (#2124, #2312)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  await expect(page.getByRole('button', { name: 'Add all my agents' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Add access', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Add space access' });
  const box = recipientBox(dialog);
  const privilege = dialog.getByRole('radiogroup', { name: 'Privilege', exact: true });
  const radio = name => privilege.getByRole('radio', { name, exact: true });
  // One search box and the privilege RadioGroup (#2317): no combobox, listbox or option at all.
  await expect(box).toHaveAttribute('type', 'search');
  await expect(dialog.getByRole('searchbox', { name: 'Recipient', exact: true })).toHaveCount(1);
  await expect(dialog.locator('[aria-activedescendant]')).toHaveCount(0);
  await expect(box).not.toHaveAttribute('role', /.+/);
  await expect(box).toBeFocused();
  await expectPrivilege(page, dialog, ['Read', 'Read + write', 'Same as my account (Manage)'], 'Same as my account (Manage)');
  await expect(privilege).toHaveAccessibleDescription('Fixed at this level, and never above your own access.');
  await expect(dialog.getByText('Manage lets an agent administer a space')).toBeVisible();
  // Arrow keys move the selection; the Manage notice follows the checked radio.
  await radio('Same as my account (Manage)').focus();
  await page.keyboard.press('ArrowUp');
  await expect(radio('Read + write')).toBeChecked();
  await expect(radio('Read + write')).toBeFocused();
  await expect(dialog.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  await page.keyboard.press('ArrowDown');
  await expect(radio('Same as my account (Manage)')).toBeChecked();
  await expect(dialog.getByText('Manage lets an agent administer a space')).toBeVisible();
  // Empty, the box lists the account's agents, each with its type, a "Select" Button and no identifier.
  await box.focus();
  const results = recipientResults(dialog);
  await expect(results.getByRole('listitem')).toHaveText([/^Research assistantYour agentSelect$/]);
  await expect(results.getByRole('button')).toHaveText(['Select']);
  await expect(results.getByRole('button', { name: 'Select Research assistant, Your agent', exact: true })).toBeVisible();
  await expect(results.locator('[data-slot="badge"]')).toHaveText(['Your agent']);
  await expect(results).not.toContainText(accessKinds[0].id.slice(-8));
  // A pending search shows the DS Spinner; typing searches users and groups as well, with the type of every result.
  let release;
  browser.searchGate = new Promise(resolve => { release = resolve; });
  await box.fill('Cam');
  const searching = dialog.getByRole('status').filter({ hasText: 'Searching…' });
  await expect(searching.locator('[data-slot="spinner"]')).toBeVisible();
  release();
  browser.searchGate = null;
  await expect(searching).toHaveCount(0);
  await expect(results.getByRole('listitem')).toHaveText([/^Camille DurandUserSelect$/]);
  browser.hasMore = true;
  await box.fill('Research');
  await expect(results.getByRole('button', { name: 'Select Research assistant, Your agent', exact: true })).toBeVisible();
  await expect(results.getByRole('button', { name: 'Select Research team, Group', exact: true })).toBeVisible();
  // #2315: a cut search is the Recipient Field's help text, announced with the box.
  await expect(box).toHaveAccessibleDescription('First 20 matches. Refine the search.');
  await expect(dialog.getByRole('status').filter({ hasText: 'First 20 matches' })).toHaveCount(0);
  browser.hasMore = false;
  await box.fill('Research t');
  await expect(results.getByRole('button', { name: 'Select Research team, Group', exact: true })).toBeVisible();
  await expect(box).toHaveAccessibleDescription('Your agents, users or groups.');
  // Picking a user (Tab to its Button, Enter) sets Read and keeps focus in the box; Clear returns focus to the box.
  await box.fill('Cam');
  await expect(results.getByRole('listitem')).toHaveCount(1);
  await page.keyboard.press('Tab');
  await expect(results.getByRole('button', { name: 'Select Camille Durand, User', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(box).toHaveValue('Camille Durand');
  await expect(box).toHaveAccessibleDescription('User');
  await expect(box).toBeFocused();
  await expect(results).toHaveCount(0);
  await expectPrivilege(page, dialog, ['Read', 'Read + write', 'Manage'], 'Read');
  await expect(privilege).not.toHaveAccessibleDescription(/Fixed at this level/);
  await expect(dialog.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  await page.keyboard.press('Tab');
  await expect(dialog.getByRole('button', { name: 'Clear recipient', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(box).toHaveValue('');
  await expect(box).toBeFocused();
  await expect(dialog.getByRole('button', { name: 'Grant access', exact: true })).toBeDisabled();
  // An agent picked with the keyboard brings back the account's level; Enter in the box never submits the dialog.
  await page.keyboard.press('Tab');
  await expect(results.getByRole('button', { name: 'Select Research assistant, Your agent', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(box).toHaveValue('Research assistant');
  await expect(box).toHaveAccessibleDescription('Your agent');
  await expectPrivilege(page, dialog, ['Read', 'Read + write', 'Same as my account (Manage)'], 'Same as my account (Manage)');
  const sent = browser.requests.length;
  await box.press('Enter');
  await expect(dialog).toBeVisible();
  expect(browser.requests.length).toBe(sent);
  await dialog.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Space access grants' }).getByRole('row', { name: /Research assistant/ })).toContainText('Direct grant: Manage');
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'agent', recipient_id: accessKinds[0].id, previous_level: null, level: 'manage' });

  // A caller with Read + write offers that level as its own and nothing above it, reaches only its own agents (no
  // directory search is sent), and sees an identifier only to tell apart two results with the same name and type.
  browser.levels = ['read', 'write'];
  browser.agents = [accessKinds[0], { kind: 'agent', id: accessId(15), name: 'Billing scout', revision: 3, inherited_level: null },
    { kind: 'agent', id: accessId(18), name: 'Billing scout', revision: 1, inherited_level: null }];
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await page.getByRole('button', { name: 'Add access', exact: true }).click();
  await expectPrivilege(page, dialog, ['Read', 'Same as my account (Read + write)'], 'Same as my account (Read + write)');
  await box.focus();
  await expect(results.getByRole('button', { name: 'Select Billing scout, Your agent, 00000015', exact: true })).toBeVisible();
  await expect(results.getByRole('button', { name: 'Select Billing scout, Your agent, 00000018', exact: true })).toBeVisible();
  // #2315: the identifier that tells them apart is set in the font.code tokens.
  const ids = results.locator('.hm-space-access-id');
  await expect(ids).toHaveText(['00000015', '00000018']);
  await expectTokens(ids, codeTokens);
  await expect(results.getByRole('listitem')).toHaveCount(2);
  const queries = browser.queries.length;
  // Nothing found is the DS EmptyState, announced; the list is gone.
  await box.fill('Cam');
  await expect(dialog.getByRole('status').getByRole('heading', { name: 'No match', exact: true })).toBeVisible();
  await expect(results).toHaveCount(0);
  await box.fill('Research team');
  await expect(dialog.getByRole('heading', { name: 'No match', exact: true })).toBeVisible();
  await box.fill('Billing');
  await expect(results.getByRole('listitem')).toHaveCount(2);
  expect(browser.queries.length).toBe(queries);
  // With results listed, a pointer on Cancel still closes the dialog: leaving the box does not collapse the list.
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

// #2317: Cancel is the DS DialogClose (doc "Dialog": footer, "use `DialogClose` for cancel/close"). It closes the dialog
// through the dialog itself, as Escape does, sends nothing and returns focus to the row's Actions button. While a request
// is in flight it is disabled and the dialog ignores Escape, so it stays with its request until the outcome.
test('Change space access cancels through the dialog and waits for a request in flight (#2124, #2317)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light', new Map([[accessKinds[1].id, 'write']]));
  const table = page.getByRole('region', { name: 'Space access grants' });
  const actions = table.getByRole('row', { name: /Camille Durand/ }).getByRole('button', { name: /^Actions for / });
  const edit = page.getByRole('dialog', { name: 'Change space access' });
  const cancel = edit.getByRole('button', { name: 'Cancel', exact: true });
  const openEdit = async () => {
    await actions.click();
    await page.getByRole('menuitem', { name: 'Change access…', exact: true }).click();
    await expect(edit).toBeVisible();
  };
  await openEdit();
  // #2319: the current grant is a radio, checked on opening; Save waits for another level and nothing is sent meanwhile.
  await expectPrivilege(page, edit, ['Read', 'Read + write', 'Manage'], 'Read + write');
  const save = edit.getByRole('button', { name: 'Save access', exact: true });
  await expect(save).toBeDisabled();
  await chooseAccess(page, edit, 'Privilege', 'Read');
  await expect(save).toBeEnabled();
  await chooseAccess(page, edit, 'Privilege', 'Read + write');
  await expect(save).toBeDisabled();
  // A user gets no Manage notice: it is about agents.
  await chooseAccess(page, edit, 'Privilege', 'Manage');
  await expect(edit.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  await cancel.click();
  await expect(edit).toHaveCount(0);
  await expect(actions).toBeFocused();
  expect(browser.requests).toHaveLength(0);

  await openEdit();
  await chooseAccess(page, edit, 'Privilege', 'Manage');
  let release;
  browser.actionGate = new Promise(resolve => { release = resolve; });
  await edit.getByRole('button', { name: 'Save access', exact: true }).click();
  await expect.poll(() => browser.requests.length).toBe(1);
  await expect(cancel).toBeDisabled();
  await expect(edit.getByRole('radio', { name: 'Read', exact: true })).toBeDisabled();
  await page.keyboard.press('Escape');
  await cancel.click({ force: true });
  await page.waitForTimeout(300);
  await expect(edit).toBeVisible();
  release();
  browser.actionGate = null;
  await expect(edit).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Camille Durand/ })).toContainText('Direct grant: Manage');
  expect(browser.requests).toHaveLength(1);
  expect(browser.requests[0].request).toMatchObject({ recipient_kind: 'user', recipient_id: accessKinds[1].id, previous_level: 'write', level: 'manage' });
  await expectSuccessBanner(page, 'Direct grant saved.');
  expect(s.errors).toEqual([]);
});

// #2319: a caller who holds only Read can grant only Read, so "Add space access" and "Add all my agents" have a single
// level to offer. The DS RadioGroup is for two to about six options, so the level is stated (label, Badge and help text)
// rather than offered as a one-radio group; the requests still carry it.
test('a caller limited to Read sees the one level stated, not a one-radio group (#2124, #2319)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  browser.levels = ['read'];
  browser.agents = manyAgents;
  await page.getByRole('button', { name: 'Refresh access' }).click();
  const fixed = dialog => dialog.locator('.hm-space-access-fixed');
  const expectStated = async dialog => {
    await expect(dialog.getByRole('radiogroup')).toHaveCount(0);
    await expect(dialog.getByRole('radio')).toHaveCount(0);
    await expect(dialog.getByRole('combobox')).toHaveCount(0);
    await expect(fixed(dialog)).toHaveText('Privilege Same as my account (Read)');
    await expect(fixed(dialog).locator('[data-slot="badge"]')).toHaveText('Same as my account (Read)');
    await expect(dialog).toContainText('Fixed at this level, and never above your own access.');
    await expect(dialog.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  };
  await page.getByRole('button', { name: 'Add access', exact: true }).click();
  const add = page.getByRole('dialog', { name: 'Add space access' });
  await expectStated(add);
  await pickRecipient(add, '', manyAgents[2]);
  await expectStated(add);
  await add.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(add).toHaveCount(0);
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'agent', recipient_id: manyAgents[2].id,
    previous_level: null, level: 'read' });
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  const all = page.getByRole('dialog', { name: 'Add all my agents' });
  await expectStated(all);
  await all.getByRole('button', { name: 'Add 2 agents', exact: true }).click();
  await expectSuccessBanner(page, '2 of 2 agents added.');
  expect(browser.requests.slice(-2).map(body => body.request)).toEqual(manyAgents.slice(0, 2).map(agent => expect.objectContaining({
    recipient_kind: 'agent', recipient_id: agent.id, previous_level: null, level: 'read' })));
  expect(s.errors).toEqual([]);
});

// #2124 round 1 (F1): removing a grant is a destructive confirmation, so it is the DS AlertDialog: role
// `alertdialog`, the question as its name and the consequence as its description, no close icon, no dismissal by an
// outside click, the action named by its verb. #2317: its footer holds only its two AlertDialogClose choices, so every
// outcome closes it and is reported on the card: a refusal as before, and a declined identity confirmation (nothing
// changed) too.
// #2321: a press on the backdrop of the Remove confirmation neither closes it nor moves focus out of it. The pinned design-system
// AlertDialog drops focus to `body` there (its full-screen viewport takes the press), so the screen guards it: the control that
// had focus keeps it, under both motion settings, and presses inside the dialog and after it closed behave as before.
for (const reducedMotion of ['no-preference', 'reduce']) {
  test(`Remove grant keeps focus inside the alert dialog after a backdrop press, ${reducedMotion} (#2321)`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ reducedMotion });
    const { browser, s } = await browserSpaceAccess(page, 'light', new Map([[accessKinds[1].id, 'write']]));
    const access = page.locator('[data-space-access="common"]');
    await access.getByRole('button', { name: 'Actions for Camille Durand (User)', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Remove grant…', exact: true }).click();
    const remove = page.getByRole('alertdialog', { name: 'Remove the direct grant for Camille Durand?', exact: true });
    const cancel = remove.getByRole('button', { name: 'Cancel', exact: true });
    const confirm = remove.getByRole('button', { name: 'Remove grant', exact: true });
    await expect(cancel).toBeFocused();
    for (const [x, y] of [[20, 880], [8, 8], [1400, 40]]) {
      await page.mouse.click(x, y);
      await page.waitForTimeout(300);
      await expect(remove).toBeVisible();
      await expect(cancel).toBeFocused();
      await expect(cancel).toBeVisible();
    }
    await page.keyboard.press('Tab');
    await expect(confirm).toBeFocused();
    await page.mouse.click(20, 880);
    await page.waitForTimeout(300);
    await expect(remove).toBeVisible();
    await expect(confirm).toBeFocused();
    // Presses inside the dialog are untouched: its text still takes focus to the dialog, Cancel still answers.
    await remove.getByRole('heading').click();
    await expect.poll(() => remove.evaluate(el => el === document.activeElement || el.contains(document.activeElement))).toBe(true);
    await cancel.click();
    await expect(remove).toHaveCount(0);
    expect(browser.requests).toHaveLength(0);
    await expect(access.getByRole('button', { name: 'Actions for Camille Durand (User)', exact: true })).toBeFocused();
    // Once it closed, a press on the page moves focus as usual (no guard left behind).
    await access.getByRole('button', { name: 'Refresh access', exact: true }).click();
    await expect(access.getByRole('button', { name: 'Refresh access', exact: true })).toBeFocused();
    expect(s.errors).toEqual([]);
  });
}

test('Remove grant asks in an alert dialog and reports a declined identity confirmation on the card (#2124, #2317)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light', new Map([[accessKinds[1].id, 'write'], [accessKinds[2].id, 'manage']]));
  const access = page.locator('[data-space-access="common"]');
  const table = page.getByRole('region', { name: 'Space access grants' });
  const openRemove = async name => {
    await table.getByRole('row', { name: new RegExp(name) }).getByRole('button', { name: /^Actions for / }).click();
    await page.getByRole('menuitem', { name: 'Remove grant…', exact: true }).click();
  };
  await openRemove('Camille Durand');
  const remove = page.getByRole('alertdialog', { name: 'Remove the direct grant for Camille Durand?', exact: true });
  await expect(remove).toHaveAccessibleDescription('Its direct access to this space ends. Inherited access can remain.');
  await expect(page.getByRole('dialog', { name: 'Remove the direct grant for Camille Durand?' })).toHaveCount(0);
  await expect(remove.getByRole('button')).toHaveText(['Cancel', 'Remove grant']);
  await expect.poll(() => remove.evaluate(el => el.contains(document.activeElement))).toBe(true);
  // An outside click does not dismiss it.
  await page.mouse.click(8, 8);
  await page.waitForTimeout(300);
  await expect(remove).toBeVisible();
  // An identity confirmation keeps it open with nothing changed; confirmed, the second press removes the grant.
  browser.stepUp.add(accessKinds[1].id);
  await remove.getByRole('button', { name: 'Remove grant', exact: true }).click();
  const confirm = page.getByRole('dialog', { name: 'Confirm it is you' });
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', { name: 'Cancel' }).click();
  await expect(remove).toHaveCount(0);
  const declined = access.locator('[data-slot="banner"][data-status="warning"]');
  await expect(declined).toHaveRole('alert');
  await expect(declined).toContainText('Confirm your identity to continue. Nothing was changed.');
  await expect(table.getByRole('row', { name: /Camille Durand/ })).toContainText('Direct grant: Read + write');
  await expect.poll(() => access.evaluate(el => el.contains(document.activeElement))).toBe(true);
  expect(browser.requests).toHaveLength(1);
  // Confirmed meanwhile, the next removal goes through.
  await openRemove('Camille Durand');
  await expect(remove.getByRole('button')).toHaveText(['Cancel', 'Remove grant']);
  await remove.getByRole('button', { name: 'Remove grant', exact: true }).click();
  await expect(remove).toHaveCount(0);
  await expect(declined).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Camille Durand/ })).toContainText('No direct grant');
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'user', recipient_id: accessKinds[1].id, previous_level: 'write', level: null });
  await expect.poll(() => access.evaluate(el => el.contains(document.activeElement))).toBe(true);
  // A refusal closes it and is reported on the card; nothing claims success.
  browser.refuse.add(accessKinds[2].id);
  await openRemove('Research team');
  const group = page.getByRole('alertdialog', { name: 'Remove the direct grant for Research team?', exact: true });
  await expect(group).toHaveAccessibleDescription('Its direct access to this space ends.');
  await group.getByRole('button', { name: 'Remove grant', exact: true }).click();
  await expect(group).toHaveCount(0);
  await expect(access.getByText('Your current session refused this change.')).toBeVisible();
  await expect(table.getByRole('row', { name: /Research team/ })).toContainText('Direct grant: Manage');
  // #3124: a rate limit ran nothing either, and says so instead of blaming the session.
  browser.refuse.delete(accessKinds[2].id);
  browser.rateLimit.add(accessKinds[2].id);
  await openRemove('Research team');
  await group.getByRole('button', { name: 'Remove grant', exact: true }).click();
  await expect(group).toHaveCount(0);
  await expect(access.getByText('Too many requests were sent in a short time, so this request was not run. Wait a moment, then try again.')).toBeVisible();
  await expect(access.getByText('Your current session refused this change.')).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Research team/ })).toContainText('Direct grant: Manage');
  browser.rateLimit.delete(accessKinds[2].id);
  browser.refuse.add(accessKinds[2].id);
  // Escape cancels and returns focus to the row's Actions button.
  await openRemove('Research team');
  await expect(group).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(group).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Research team/ }).getByRole('button', { name: /^Actions for / })).toBeFocused();
  // Grouped by type (#3203): removing the only group's grant, from the keyboard, drops the Groups section with its row
  // and its Actions button; focus then lands on the card, never on body.
  browser.refuse.delete(accessKinds[2].id);
  await expect(table.getByRole('heading', { level: 3 })).toHaveText(['Your agents', 'Users', 'Groups']);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menuitem', { name: 'Remove grant…', exact: true })).toBeVisible();
  await page.getByRole('menuitem', { name: 'Remove grant…', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(group).toBeVisible();
  await group.getByRole('button', { name: 'Remove grant', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(group).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Research team/ })).toHaveCount(0);
  await expect(table.getByRole('heading', { level: 3 })).toHaveText(['Your agents', 'Users']);
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'group', recipient_id: accessKinds[2].id, previous_level: 'manage', level: null });
  await expect.poll(() => access.evaluate(el => el.contains(document.activeElement) && document.activeElement !== document.body)).toBe(true);
  await expect(access.getByRole('button', { name: 'Refresh access', exact: true })).toBeFocused();
  expect(s.errors).toEqual([]);
});

// #3140: a user who never signed in but holds access is listed, its status a DS Lozenge ("Pending · never signed in");
// an active row shows none. Its grant may be reduced or removed, never raised: the dialog offers lower levels only, and at
// Read only "Remove grant…" is left. Removing its last access drops the row and focus stays on the card, never on body.
test('a pending user holding access is marked and can only be reduced or removed (#3140)', async ({ page }) => {
  const latent = latentUser;
  const { browser, s } = await browserSpaceAccess(page, 'light', new Map([[accessKinds[1].id, 'write'], [latent.id, 'write']]), [latent]);
  const access = page.locator('[data-space-access="common"]');
  const table = page.getByRole('region', { name: 'Space access grants' });
  const pendingRow = table.getByRole('row', { name: /Dominique Martin/ });
  const activeRow = table.getByRole('row', { name: /Camille Durand/ });
  await expect(pendingRow.locator('[data-slot="lozenge"]')).toHaveText('Pending · never signed in');
  await expect(pendingRow.locator('[data-slot="badge"]').first()).toHaveText('User');
  await expect(activeRow.locator('[data-slot="lozenge"]')).toHaveCount(0);
  const actions = pendingRow.getByRole('button', { name: 'Actions for Dominique Martin (User)', exact: true });
  await actions.click();
  await page.getByRole('menuitem', { name: 'Change access…', exact: true }).click();
  const edit = page.getByRole('dialog', { name: 'Change space access' });
  await expectPrivilege(page, edit, ['Read', 'Read + write'], 'Read + write');
  await chooseAccess(page, edit, 'Privilege', 'Read');
  await edit.getByRole('button', { name: 'Save access', exact: true }).click();
  await expect(edit).toHaveCount(0);
  await expect(pendingRow).toContainText('Direct grant: Read');
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'user', recipient_id: latent.id, previous_level: 'write', level: 'read' });
  await actions.click();
  await expect(page.getByRole('menuitem')).toHaveText(['Remove grant…']);
  await page.getByRole('menuitem', { name: 'Remove grant…', exact: true }).click();
  const remove = page.getByRole('alertdialog', { name: 'Remove the direct grant for Dominique Martin?', exact: true });
  await remove.getByRole('button', { name: 'Remove grant', exact: true }).click();
  await expect(remove).toHaveCount(0);
  await expect(pendingRow).toHaveCount(0);
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'user', recipient_id: latent.id, previous_level: 'read', level: null });
  await expectSuccessBanner(page, 'Direct grant removed.');
  await expect.poll(() => access.evaluate(el => el.contains(document.activeElement))).toBe(true);
  // The active row still offers every level, as before.
  await activeRow.getByRole('button', { name: /^Actions for / }).click();
  await page.getByRole('menuitem', { name: 'Change access…', exact: true }).click();
  await expectPrivilege(page, edit, ['Read', 'Read + write', 'Manage'], 'Read + write');
  expect(browser.requests).toHaveLength(2);
  expect(s.errors).toEqual([]);
});

// #2310: a row's Actions name carries the last 8 characters of the id only to tell apart two rows with the same name
// and type, the rule the Add dialog results follow; a row with a unique name and type has none.
test('a grants row names its identifier only beside a row alike (#2124, #2310)', async ({ page }) => {
  const scouts = [{ kind: 'agent', id: accessId(15), name: 'Billing scout', revision: 3, inherited_level: null },
    { kind: 'agent', id: accessId(18), name: 'Billing scout', revision: 1, inherited_level: null }];
  const { browser, s } = await browserSpaceAccess(page, 'light', new Map([[accessKinds[1].id, 'write'], [scouts[0].id, 'read'], [scouts[1].id, 'write']]));
  browser.agents = [accessKinds[0], ...scouts];
  const access = page.locator('[data-space-access="common"]');
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await expect(access.getByRole('region', { name: 'Space access grants' })).toContainText('Billing scout');
  await expectRecipientKinds(access, [accessKinds[0], ...scouts, accessKinds[1]],
    ['Billing scout (Your agent · 00000015)', 'Billing scout (Your agent · 00000018)', 'Camille Durand (User)']);
  await access.getByRole('button', { name: 'Actions for Billing scout (Your agent · 00000018)', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Remove grant…', exact: true }).click();
  await page.getByRole('alertdialog', { name: 'Remove the direct grant for Billing scout?', exact: true }).getByRole('button', { name: 'Remove grant', exact: true }).click();
  expect(browser.requests.at(-1).request).toMatchObject({ recipient_kind: 'agent', recipient_id: scouts[1].id, previous_level: 'write', level: null });
  // Once alone, the remaining scout loses its identifier.
  await expectRecipientKinds(access, [accessKinds[0], scouts[0], accessKinds[1]], ['Billing scout (Your agent)', 'Camille Durand (User)']);
  expect(s.errors).toEqual([]);
});

const manyAgents = [accessKinds[0],
  { kind: 'agent', id: accessId(15), name: 'Billing scout', revision: 3, inherited_level: null },
  { kind: 'agent', id: accessId(16), name: 'Support triage', revision: 2, inherited_level: null }];

// #2124 "Add all my agents": one ordinary grant per listed agent, in turn, each with its own request ID.
test('Add all my agents grants every listed agent one at a time (#2124)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  browser.agents = manyAgents;
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Add all my agents' });
  await expect(dialog.getByRole('list', { name: 'Agents to add' }).getByRole('listitem')).toHaveText(manyAgents.map(row => row.name));
  const all = await expectPrivilege(page, dialog, ['Read', 'Read + write', 'Same as my account (Manage)'], 'Same as my account (Manage)');
  await expect(all).toHaveAccessibleDescription('Fixed at this level, and never above your own access.');
  await expect(dialog.getByText('Manage lets an agent administer a space')).toBeVisible();
  await chooseAccess(page, dialog, 'Privilege', 'Read + write');
  await expect(all.getByRole('radio', { name: 'Read + write', exact: true })).toBeChecked();
  await expect(dialog.getByText('Manage lets an agent administer a space')).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Add 3 agents', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '3 of 3 agents added.' })).toBeVisible();
  await expectSuccessBanner(page, '3 of 3 agents added.');
  const table = page.getByRole('region', { name: 'Space access grants' });
  for (const agent of manyAgents) await expect(table.getByRole('row', { name: new RegExp(agent.name) })).toContainText('Direct grant: Read + write');
  expect(browser.requests.map(body => body.request)).toEqual(manyAgents.map(agent => expect.objectContaining({
    recipient_kind: 'agent', recipient_id: agent.id, expected_revision: agent.revision, previous_level: null, level: 'write' })));
  expect(new Set(browser.requests.map(body => body.parent_request_id)).size).toBe(3);
  // Every agent now holds a direct grant: nothing is left to add in one action.
  await expect(page.getByRole('button', { name: 'Add all my agents' })).toHaveCount(0);

  // A personal space offers no grant at all, so neither action.
  s.kind = 'personal';
  await page.locator('#portalRefresh').click();
  await expect(page.getByRole('heading', { name: 'This personal space is private' })).toBeVisible();
  for (const name of ['Add access', 'Add all my agents']) await expect(page.getByRole('button', { name })).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

// #3124: a rate limit stops the loop like a refusal, in its own words.
for (const [stop, reason] of [['refuse', 'Your current session refused access for Billing scout.'],
  ['rateLimit', 'Too many requests were sent in a short time, so this request was not run. Wait a moment, then try again. Billing scout was not added.']])
test(`Add all my agents stops at the first ${stop === 'refuse' ? 'refusal' : 'rate limit'} and reports the agents added (#2124)`, async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  browser.agents = manyAgents;
  browser[stop].add(manyAgents[1].id);
  await page.getByRole('button', { name: 'Refresh access' }).click();
  const reads = browser.reads;
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Add all my agents' });
  await dialog.getByRole('button', { name: 'Add 3 agents', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  const notice = page.locator('[data-space-access="common"]').getByText(/agents added/);
  await expect(notice).toHaveText(`1 of 3 agents added. ${reason} Review current access before trying again.`);
  // The third agent is never sent once the second is refused, and the view is read again.
  expect(browser.requests.map(body => body.request.recipient_id)).toEqual([manyAgents[0].id, manyAgents[1].id]);
  await expect.poll(() => browser.reads).toBeGreaterThan(reads);
  const table = page.getByRole('region', { name: 'Space access grants' });
  await expect(table.getByRole('row', { name: /Research assistant/ })).toContainText('Direct grant: Manage');
  await expect(table.getByRole('row', { name: /Billing scout/ })).toHaveCount(0);
  // The two agents still without a grant remain available to add.
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  await expect(dialog.getByRole('list', { name: 'Agents to add' }).getByRole('listitem')).toHaveText(['Billing scout', 'Support triage']);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(s.errors).toEqual([]);
});

// The stop rule of #2124: an identity confirmation stops the loop like any other outcome. Asked before the first grant,
// nothing changed and the dialog stays open to start again; asked later, the agents already added are reported.
test('Add all my agents stops for an identity confirmation and starts again from the agents left (#2124)', async ({ page }) => {
  const { browser, s } = await browserSpaceAccess(page, 'light');
  browser.agents = manyAgents;
  browser.stepUp.add(manyAgents[0].id);
  await page.getByRole('button', { name: 'Refresh access' }).click();
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Add all my agents' });
  await dialog.getByRole('button', { name: 'Add 3 agents', exact: true }).click();
  const confirm = page.getByRole('dialog', { name: 'Confirm it is you' });
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog).toContainText('Confirm your identity to continue. Nothing was changed.');
  expect(browser.requests).toHaveLength(1);

  // Confirmed meanwhile; this time the second agent needs a new confirmation.
  browser.stepUp.add(manyAgents[1].id);
  await dialog.getByRole('button', { name: 'Add 3 agents', exact: true }).click();
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('[data-space-access="common"]').getByText(/agents added/))
    .toHaveText('1 of 3 agents added. Confirm your identity, then add the remaining agents.');
  expect(browser.requests.map(body => body.request.recipient_id)).toEqual([manyAgents[0].id, manyAgents[0].id, manyAgents[1].id]);
  await page.getByRole('button', { name: 'Add all my agents', exact: true }).click();
  await dialog.getByRole('button', { name: 'Add 2 agents', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '2 of 2 agents added.' })).toBeVisible();
  await expectSuccessBanner(page, '2 of 2 agents added.');
  expect(browser.requests.slice(3).map(body => body.request.recipient_id)).toEqual([manyAgents[1].id, manyAgents[2].id]);
  expect(new Set(browser.requests.map(body => body.parent_request_id)).size).toBe(5);
  expect(s.errors).toEqual([]);
});
