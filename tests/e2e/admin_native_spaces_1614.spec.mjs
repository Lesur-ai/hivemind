// #1614 action wiring on the compiled public Portal. Synthetic API contracts;
// real OIDC/B1/storage handler evidence is in test_auth_native_spaces.py.
import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { test, expect } from '@playwright/test';
import { serveSpace, ROOT } from './fixtures/space-frame-781.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { cardLayoutDefects, smallTouchTargets } from './fixtures/portal-entry.mjs';
import { spaceListResponse } from './fixtures/portal-634.mjs';

const ORIGIN = 'https://portal-1614.e2e';
const OUT = path.join(ROOT, '.artifacts/native-spaces-1614');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const INCARNATION = '2026-11-01T12:00:00.000000Z';
const session = (operator, manager = false) => ({ user_id: id(1), email: 'owner@example.org', permissions: ['read'],
  session_id: id(3), tenant_id: id(4), tenant_admin: manager,
  connection_id: id(2), expires_at_utc: new Date(Date.now() + 3600000).toISOString(),
  operator_scope: operator ? 'deployment_operator' : 'none', operator_available: operator });

async function prepare(page, { operator = true, manager = false } = {}) {
  const state = await serveSpace(page, { origin: ORIGIN, permissions: ['read'] });
  state.present = false; state.nativeCalls = []; state.nativeHeaders = []; state.nameCalls = [];
  state.setupCalls = []; state.grantCalls = []; state.recipients = []; state.lists = []; state.listRefusals = 0;
  state.flowGate = null; state.flowFailure = false;
  await page.context().addCookies([{ name: '__Host-hivemind_csrf', value: 'synthetic-csrf', url: ORIGIN, secure: true, sameSite: 'Lax' }]);
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const url = new URL(route.request().url());
    const endpoint = url.pathname.split('/browser/')[1];
    if (endpoint === 'session') return route.fulfill({ json: { ...session(operator, manager), display_name: 'Camille Durand' } });
    if (endpoint === 'activity') return route.fulfill({ json: { expires_at_utc: session(operator).expires_at_utc } });
    if (endpoint === 'tenant' && route.request().method() === 'GET') {
      return route.fulfill({ json: { tenants: [{ tenant_id: id(4), name: 'Research' }] } });
    }
    if (endpoint === 'access') return route.fulfill({ json: { user_id: id(1), operator,
      scopes: { actions: ['read'], capability_flags: [], operator_scope: operator ? 'deployment_operator' : 'none' },
      users: [], service_accounts: [], agents: [], credentials: [], groups: [], memberships: [], projects: [],
      space_projects: [], grants: [], spaces: state.present ? [{ space_id: 'billing-api', actions: ['manage', 'read', 'write'] }] : [], personal_spaces: [] } });
    if (endpoint === 'providers') return route.fulfill({ json: { providers: [] } });
    if (endpoint === 'space-setup') {
      const query = url.searchParams.get('q');
      if (url.search === '' && state.flowFailure) return route.fulfill({ status: 500, json: {} });
      if (url.search === '' && state.flowGate) await state.flowGate; // #3314: holds the wizard's opening flow read
      return route.fulfill({ json: query === null ? { agents: state.agents || [], short_threshold: state.shortThreshold ?? 20,
        mid_file_threshold_bytes: 35000, mid_archive_eligibility: state.archiveEligibility || 'eligible' } :
        { recipients: state.recipients.filter(row => row.name.toLowerCase().includes(query.toLowerCase())), has_more: false } });
    }
    if (endpoint === 'access/actions') {
      const payload = route.request().postDataJSON();
      state.grantCalls.push(payload);
      if (state.grantRefusal?.(payload)) return route.fulfill({ status: 503, json: { error: 'control_state' } });
      return route.fulfill({ json: { status: 'committed', parent_request_id: payload.parent_request_id } });
    }
    throw new Error(`Unexpected browser route: ${endpoint}`);
  });
  await page.route(`${ORIGIN}/api/tool`, async route => {
    const req = route.request().postDataJSON(), a = req.arguments || {};
    if (state.bulkSpaces && req.tool === 'space_list') {
      if (state.bulkListGate) await state.bulkListGate;
      return route.fulfill({ json: state.bulkListFailure ? { status: 'error', message: 'Space list temporarily unavailable' }
        : spaceListResponse(state.bulkSpaces, a) });
    }
    if (state.bulkSpaces && req.tool === 'bank_consolidation_queues') return route.fulfill({ json: {
      status: 'ok', lanes: spaceListResponse(state.bulkSpaces).spaces.map(space => space.consolidation),
    } });
    if (state.bulkSpaces && req.tool === 'bank_consolidate') {
      state.nativeCalls.push(req); state.nativeHeaders.push(route.request().headers());
      if (state.bulkUnconfirmed) return route.fulfill({ json: { status: 'truncated' } });
      return route.fulfill({ json: { status: 'queued', space_id: a.space_id, job_id: `job-${a.space_id}` } });
    }
    // #2942: the Spaces list's page reads (they include LONG), and the first pages the catalog refuses while it
    // publishes the created space.
    const pageRead = req.tool === 'space_list' && a.include_long === true;
    if (pageRead) state.lists.push({ present: state.present, cursor: !!a.cursor });
    if (pageRead && state.present && state.listRefusals > 0) {
      state.listRefusals -= 1;
      return route.fulfill({ json: { status: 'error', code: 'cursor_invalid', message: 'The cursor is invalid or no longer applies' } });
    }
    if (req.tool === 'space_list') return route.fulfill({ json: { status: 'ok', total: Number(state.present),
      spaces: state.present ? [{ space_id: 'billing-api', display_name: state.displayName, description: 'Team memory', owner: state.owner }] : [] } });
    if (req.tool === 'long_pending_list') return route.fulfill({ json: { status: 'ok', captures: [], count: 0, capture_count: 0,
      file_count: 0, limit: 25, offset: 0, partial: false, has_more: false, read_at: '2026-11-01T12:00:00Z', automation: { archive_enabled: true } } });
    if (req.tool === 'ontology_list') return route.fulfill({ json: { status: 'ok', ontologies: state.ontologies || [] } });
    if (req.tool === 'ontology_get' && a.name === 'software-development') return route.fulfill({ json: {
      status: 'ok', content: 'name: software-development\ndescription: Software development projects\nentity_types:\n  - name: Package\nrelation_types:\n  - name: IMPORTS\n',
    } });
    if (req.tool === 'space_auto_consolidation') {
      state.setupCalls.push(req);
      if (state.policyRefusal) return route.fulfill({ json: { status: 'error', message: 'Synthetic policy refusal' } });
      state.short = a.threshold;
      return route.fulfill({ json: { status: 'ok' } });
    }
    if (req.tool === 'space_info' && state.infoGate) await state.infoGate; // #2240: holds a refresh pending
    if (req.tool === 'space_info') return route.fulfill({ json: { status: 'ok', space_id: a.space_id, display_name: state.displayName,
      automatic_consolidation: { space_created_at: INCARNATION, global_threshold: 20, source: state.short === undefined || state.short === 'default' ? 'instance' : 'space',
        threshold: state.short === undefined || state.short === 'default' ? 20 : state.short, },
      description: 'Team memory', owner: '', created_at: '2026-11-01T12:00:00Z', can_delete: operator, session_actions: operator ? ['manage', 'read', 'write'] : ['read'],
      hive_status_label: 'local_only', live: { notes_count: 0, total_size: 0 }, bank: { files_count: 6, total_size: 1200 }, ...state.detailInfo } });
    if (req.tool === 'space_update' && typeof a.display_name === 'string') {
      state.nameCalls.push(a);
      state.displayName = a.display_name;
      return route.fulfill({ json: { status: 'ok', space_id: a.space_id, display_name: state.displayName } });
    }
    if (req.tool === 'space_create' || req.tool === 'space_delete') {
      state.nativeCalls.push(req); state.nativeHeaders.push(route.request().headers());
      if (req.tool === 'space_create' && state.createGate) await state.createGate;
      if (req.tool === 'space_create' && state.createResponse) return route.fulfill({ json: state.createResponse(req, state.nativeCalls.length) });
      if (!operator && !(manager && req.tool === 'space_create')) return route.fulfill({ json: { status: 'error', code: 'access_denied', message: 'Current operator rights are required' } });
      if (state.partial && req.tool === 'space_delete') return route.fulfill({ json: { status: 'partial',
        recovery_required: true, marker_preserved: true, files_total: 10, files_deleted: 3,
        failed_keys: ['billing-api/live/retained.md'], message: 'Payload deletion is incomplete.',
        recovery: { retry_safe: true, action: 'Retry space_delete with the same space_id.' } } });
      state.present = req.tool === 'space_create';
      if (state.present) { state.owner = a.owner; state.displayName = a.display_name; }
      return route.fulfill({ json: { status: state.present ? 'created' : 'deleted', space_id: a.space_id,
        space_created_at: INCARNATION,
        files_deleted: 10, files_total: 10, access_grants_removed: 1 } });
    }
    return route.fallback();
  });
  return state;
}

async function capture(page, label, interaction = null) {
  // Changed controls keep catalogue paint. Existing layout/copy styles are
  // reused unchanged from #1197/#1519 and checked in the complete captures.
  const scope = '.hm-coss[data-slot="button"],.hm-coss[data-slot="input"],.hm-coss[data-slot="dialog-title"],.hm-coss[data-slot="dialog-description"],[data-space-row],[data-space-row] :is([data-slot="lozenge"], [data-slot="badge"]),#spacesBatch .hm-coss';
  fs.mkdirSync(OUT, { recursive: true });
  await page.evaluate(() => document.fonts.ready);
  await compareDashboardDesignSystem(page, `1614-${label}`, interaction, { scope, minimum: 3, screen: await page.locator('html').getAttribute('data-hm-screen'), exclude: '.hm-legacy-fragment', outputDir: OUT });
  await page.screenshot({ path: path.join(OUT, `${label}.png`), fullPage: await page.getByRole('dialog').count() === 0, animations: 'disabled' });
  if (label.startsWith('bulk-')) {
    const sha = file => createHash('sha256').update(fs.readFileSync(file)).digest('hex');
    const theme = await page.locator('html').getAttribute('data-hm-theme');
    const comparison = `1614-${label}-${theme}.json`;
    fs.writeFileSync(path.join(OUT, `${label}-identity.json`), JSON.stringify({ label, theme,
      viewport: page.viewportSize(), interaction, screenshotSha256: sha(path.join(OUT, `${label}.png`)),
      comparison, comparisonSha256: sha(path.join(OUT, comparison)),
      sourceSha256: Object.fromEntries(['src/live_mem/static/js/admin/views-spaces.js',
        'frontend/portal/src/shell/SpacesView.jsx', 'frontend/portal/src/shell/space.css', 'src/live_mem/static/portal/manifest.json']
        .map(file => [file, sha(path.join(ROOT, file))])),
    }, null, 2) + '\n');
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
}

for (const theme of ['light', 'dark']) for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
  test(`native create/open/delete, ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await prepare(page);
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.getByRole('button', { name: 'Create space', exact: true }).first()).toBeVisible();
    await page.getByRole('button', { name: 'Create space', exact: true }).first().click();
    const create = page.getByRole('dialog', { name: 'Create space' });
    await create.getByRole('textbox', { name: 'Display name' }).fill('Bílling API');
    await expect(create.getByRole('textbox', { name: 'Space ID' })).toHaveValue('billing-api');
    await create.getByRole('textbox', { name: 'Description' }).fill('Team memory');
    await capture(page, `${width}-${theme}-create`);
    await sendCreate(create);
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.locator('#spacesPage')).toContainText('Bílling API');
    // #2810 (supersedes #2074): the creator's name is no longer stored or listed as an owner label.
    await expect(page.locator('#spacesPage')).not.toContainText('Camille Durand');
    await expect(page.getByRole('heading', { name: 'Create token', exact: true })).toHaveCount(0);
    await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
    await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
    await expect(page.getByRole('heading', { name: 'Bílling API', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Danger zone', exact: true })).toBeVisible();
    // #2178: a session that can manage the space gets no access badge beside the title; only "Read only" remains,
    // because it explains missing actions. #2240: "Access unknown" is gone.
    await expect(page.locator('[data-space-base]').getByText(/^(Can manage|Can write|Access unknown)$/)).toHaveCount(0);
    await capture(page, `${width}-${theme}-settings`);
    await page.getByRole('button', { name: 'Edit display name', exact: true }).click();
    await page.getByRole('textbox', { name: 'Space display name', exact: true }).fill('Finance Service');
    await capture(page, `${width}-${theme}-display-name-edit`);
    await page.getByRole('button', { name: 'Save display name', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Finance Service', exact: true })).toBeVisible();
    await expect(page).toHaveURL(/#\/spaces\/billing-api\/settings$/);
    expect(state.nameCalls).toEqual([{ space_id: 'billing-api', display_name: 'Finance Service' }]);
    await page.getByRole('button', { name: 'Delete space', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByRole('button', { name: 'Delete space', exact: true })).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Delete space', exact: true })).toBeFocused();
    await page.getByRole('button', { name: 'Delete space', exact: true }).click();
    await dialog.getByRole('textbox').fill('billing-api');
    await capture(page, `${width}-${theme}-delete`);
    await dialog.getByRole('button', { name: 'Delete space', exact: true }).click();
    await expect(page).toHaveURL(/#\/spaces$/);
    expect(state.nativeCalls.map(call => call.tool)).toEqual(['space_create', 'space_delete']);
    expect(state.nativeCalls[0].arguments).toMatchObject({ space_id: 'billing-api', display_name: 'Bílling API' });
    expect(state.nativeCalls[1].arguments).toEqual({ space_id: 'billing-api', confirm: true });
    expect(state.nativeHeaders.every(headers => headers['x-hivemind-csrf'] === 'synthetic-csrf' && !headers.authorization)).toBe(true);
    expect(state.errors).toEqual([]);
  });
}

// #1876: one DS dialog for every Create space entry, with the guarded recovery states.
const openDialog = async (page, opener) => {
  await opener.click();
  const dialog = page.getByRole('dialog', { name: 'Create space' });
  await expect(dialog).toBeVisible();
  return dialog;
};
const fillCreate = async (dialog, id = 'billing-api') => dialog.getByRole('textbox', { name: 'Space ID' }).fill(id);
const nextStep = async dialog => {
  // #3314: a settled step re-render (gating lift or step switch) can replace the button node between
  // two clicks; wait for the enabled button of the current step before clicking it.
  const button = dialog.getByRole('button', { name: 'Continue', exact: true });
  await expect(button).toBeVisible();
  await expect(button).toBeEnabled();
  await button.click();
};
const advanceToOntology = async dialog => {
  await nextStep(dialog);
  await dialog.getByRole('button', { name: 'Use instance default', exact: true }).click();
  await nextStep(dialog);
  await nextStep(dialog);
  await nextStep(dialog);
};
const sendCreate = async dialog => {
  if (await dialog.getByRole('textbox', { name: 'Space ID' }).isVisible()) await advanceToOntology(dialog);
  while (!await dialog.getByRole('button', { name: 'Create space', exact: true }).isVisible()) await nextStep(dialog);
  await dialog.getByRole('button', { name: 'Create space', exact: true }).click();
};
const PARTIAL = (retrySafe, action) => () => ({ status: 'partial', recovery_required: true, message: 'commit marker not confirmed',
  recovery: { retry_safe: retrySafe, action } });

test('the header and the empty state open the same dialog, which closes and reopens clean', async ({ page }) => {
  const state = await prepare(page);
  await page.goto(`${ORIGIN}/#/spaces`);
  const launchers = page.getByRole('button', { name: 'Create space', exact: true });
  await expect(launchers).toHaveCount(2);
  for (const index of [0, 1]) {
    const opener = launchers.nth(index);
    const dialog = await openDialog(page, opener);
    await expect(page.getByRole('dialog')).toHaveCount(1);
    await expect(dialog.getByRole('textbox', { name: 'Display name' })).toBeFocused();
    await expect(dialog.getByText('Step 1 of 6')).toBeVisible();
    // #2810 (supersedes #2074): the wizard has no Owner label field.
    await expect(dialog.getByLabel('Owner label')).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: 'Optional owner label' })).toHaveCount(0);
    await fillCreate(dialog, 'typed-then-closed');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(opener).toBeFocused();
  }
  const dialog = await openDialog(page, launchers.first());
  await expect(dialog.getByRole('textbox', { name: 'Space ID' })).toHaveValue('');
  expect(state.nativeCalls).toEqual([]);
});

test('every supported input stays reachable and the request keeps its exact attribution', async ({ page }) => {
  const state = await prepare(page);
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await dialog.getByRole('textbox', { name: 'Description' }).fill('  Team memory  ');
  await dialog.getByRole('textbox', { name: 'Description' }).press('Enter');
  await dialog.getByRole('button', { name: 'Write custom rules' }).click();
  await dialog.getByRole('textbox', { name: 'Rules (Markdown)' }).fill('# Rules');
  // #2134: browsing the library and coming back keeps the custom draft.
  await dialog.getByRole('button', { name: 'Browse templates' }).click();
  await dialog.getByRole('button', { name: 'Write custom rules' }).click();
  await expect(dialog.getByRole('textbox', { name: 'Rules (Markdown)' })).toHaveValue('# Rules');
  await sendCreate(dialog);
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Create space', exact: true }).first()).toBeFocused();
  // #2810: the request carries no owner label.
  expect(state.nativeCalls.map(call => call.arguments)).toEqual([{ space_id: 'billing-api', description: 'Team memory', rules: '# Rules' }]);
});

for (const width of [1280, 390]) test(`wizard applies selected marketplace rules, memory settings and multiple recipient grants with resumable results at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 844 });
  const state = await prepare(page);
  state.ontologies = [{ name: 'software-development', description: 'Software development projects' }];
  state.recipients = [{ id: id(30), kind: 'user', name: 'Camille', groups: [id(31), id(32)] },
    { id: id(31), kind: 'group', name: 'Product team' }, { id: id(32), kind: 'group', name: 'Research team' }];
  state.agents = [{ id: id(33), kind: 'agent', name: 'Codex' }, { id: id(34), kind: 'agent', name: 'Research assistant' }];
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  // #3314: with an eligible agent the wizard keeps its seven steps and the My agents step.
  await expect(dialog.getByText('Step 1 of 7')).toBeVisible();
  await expect(dialog.locator('[aria-label="Setup steps"]')).toContainText('My agents');
  await fillCreate(dialog);
  await nextStep(dialog);
  // #2134: the instance default and custom rules come first, on screen without scrolling the catalogue;
  // the library follows the dialog's width with whole titles, one-line actions and aligned footers.
  const withoutTemplate = dialog.getByRole('group', { name: 'Rules without a template' });
  const library = dialog.getByLabel('Rules library', { exact: true });
  for (const name of ['Use instance default', 'Write custom rules']) {
    const box = await withoutTemplate.getByRole('button', { name, exact: true }).boundingBox();
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    expect(box.y).toBeLessThan((await library.boundingBox()).y);
  }
  expect(await cardLayoutDefects(page, '[role="dialog"] .hm-ontology-selection')).toEqual({
    cards: 7, brokenWords: [], wrappedActions: [], misalignedRows: [] });
  await dialog.getByRole('button', { name: 'View details for Standard' }).click();
  await expect(dialog.getByRole('heading', { name: 'Standard', exact: true })).toBeVisible();
  await dialog.getByRole('button', { name: 'Use this template' }).click();
  await nextStep(dialog);
  await dialog.getByRole('radio', { name: 'At a custom note count' }).click();
  await dialog.getByRole('spinbutton', { name: 'Eligible notes' }).fill('42');
  await nextStep(dialog);
  await dialog.getByRole('radio', { name: 'Custom size' }).click();
  await dialog.getByRole('spinbutton', { name: 'Target size in UTF-8 bytes' }).fill('38000');
  await dialog.getByRole('radio', { name: 'Off', exact: true }).click();
  await nextStep(dialog);
  await dialog.getByRole('button', { name: 'Browse models' }).click();
  await dialog.getByRole('button', { name: 'View details for Software development' }).click();
  await expect(dialog.getByRole('button', { name: 'Continue', exact: true })).toBeDisabled();
  await dialog.getByRole('button', { name: 'Use this model' }).click();
  await nextStep(dialog);
  await dialog.getByRole('radio', { name: 'All eligible agents · 2' }).click();
  // #2134: choosing Manage explains it next to the level, announced as an alert, with no link while
  // the product documentation is unpublished (#1688); keyboard focus stays on the level control.
  const manageNotice = dialog.getByText('Manage lets an agent administer a space', { exact: true });
  await expect(manageNotice).toHaveCount(0);
  const level = dialog.getByRole('combobox', { name: 'Agent access level' });
  await level.focus();
  await page.keyboard.press('Enter');
  await page.getByRole('option', { name: 'Read + write + manage', exact: true }).click();
  await expect(manageNotice).toBeVisible();
  const notice = dialog.getByRole('alert').filter({ hasText: 'Manage lets an agent administer a space' });
  await expect(notice).toContainText('most agents need only Read + write');
  await expect(notice.getByRole('link')).toHaveCount(0);
  await expect(level).toBeFocused();
  await dialog.getByRole('combobox', { name: 'Agent access level' }).click();
  await page.getByRole('option', { name: 'Read', exact: true }).click();
  await expect(manageNotice).toHaveCount(0);
  await nextStep(dialog);
  await dialog.getByRole('button', { name: 'Review space settings' }).click();
  await expect(dialog.getByLabel('Space settings')).toContainText('Research assistant');
  await expect(dialog.getByLabel('Space settings')).not.toContainText('Owner label');  // #2810
  await dialog.getByRole('button', { name: 'Back', exact: true }).click();
  await dialog.getByRole('radio', { name: 'Selected agents' }).click();
  await dialog.getByRole('checkbox', { name: 'Codex' }).click();
  await nextStep(dialog);
  const search = dialog.getByRole('searchbox', { name: 'Find people or groups' });
  for (const [query, name, level] of [['Cam', 'Camille', 'Read'], ['team', 'Product team', 'Read + write'],
      ['team', 'Research team', 'Read + write + manage']]) {
    await search.fill(query);
    await dialog.getByRole('button', { name: `Add ${name}` }).click();
    await dialog.getByRole('combobox', { name: `Access for ${name}` }).click();
    await page.getByRole('option', { name: level, exact: true }).click();
  }
  await expect(dialog.getByText('Read + write + manage via Research team', { exact: true })).toBeVisible();
  await search.fill('team');
  await expect(dialog.getByText('No available recipients match.')).toBeVisible();
  expect(state.nativeCalls).toEqual([]);
  expect(state.grantCalls).toEqual([]);
  await capture(page, `wizard-access-${width}`);
  state.policyRefusal = true;
  await sendCreate(dialog);
  await expect(dialog).toContainText('Synthetic policy refusal');
  expect(state.grantCalls).toEqual([]);
  const ruleBytes = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/public-rules/live-mem.standard.memory.bank.md'), 'utf8');
  expect(state.nativeCalls[0].arguments).toMatchObject({ rules: ruleBytes, ontology: 'software-development',
    mid_file_threshold_bytes: 38000, mid_archive_enabled: false });
  expect(state.setupCalls[0].arguments.threshold).toBe(42);
  state.policyRefusal = false;
  state.grantRefusal = payload => payload.request.recipient_id === id(31);
  await dialog.getByRole('button', { name: 'Resume setup' }).click();
  await expect(dialog).toContainText('Review the outstanding access grants.');
  expect(state.grantCalls.map(call => call.request.recipient_id)).toEqual([id(33), id(30), id(31), id(32)]);
  expect(state.grantCalls.map(call => call.request.resource.actions)).toEqual([
    ['read'], ['read'], ['read', 'write'], ['manage', 'read', 'write'],
  ]);
  expect(state.grantCalls.every(call => call.request.space_incarnation === INCARNATION)).toBe(true);
  state.grantRefusal = null;
  await page.reload();
  await expect(dialog.getByRole('button', { name: 'Resume setup' })).toBeVisible();
  await dialog.getByRole('button', { name: 'Resume setup' }).click();
  await expect(dialog).toHaveCount(0);
  expect(state.nativeCalls.map(call => call.tool)).toEqual(['space_create']);
  expect(state.grantCalls[4]).toEqual(state.grantCalls[2]);
  expect(state.grantCalls).toHaveLength(5);
});

// #3314: with no eligible agent the wizard has no My agents step and no disabled options, and the
// access step says where to grant agent access later. The flow decision is read once per opening,
// so the step total never changes during one pass.
for (const theme of ['light', 'dark']) for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
  test(`zero-agent wizard drops the My agents step and explains where to grant access later, ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await prepare(page);
    state.flowGate = new Promise(resolve => { state.releaseFlow = resolve; });
    await page.goto(`${ORIGIN}/#/spaces`);
    const create = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
    // R1-F1: while the flow read settles, the loading state hides the steps and fields and blocks Continue.
    await expect(create.getByText('Loading space setup…')).toBeVisible();
    await expect(create.locator('[aria-label="Setup steps"]')).toBeHidden();
    await expect(create.locator('.hm-spaces-create-fields')).toBeHidden();
    await expect(create.getByRole('button', { name: 'Continue', exact: true })).toBeDisabled();
    if (width === 1440 && theme === 'light') {
      fs.mkdirSync(OUT, { recursive: true });
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: path.join(OUT, 'wizard-zero-loading-1440.png'), animations: 'disabled' });
    }
    state.releaseFlow();
    await expect(create.getByText('Step 1 of 6')).toBeVisible();
    await expect(create.locator('[aria-label="Setup steps"]')).not.toContainText('My agents');
    // R1-F1: the disabled agent options are not merely unvisited, they are absent from the whole wizard.
    // (The "Start from" radios of the Details step are the only radios a zero-agent dialog keeps.)
    await expect(create.getByRole('radio', { name: 'All eligible agents · 0' })).toHaveCount(0);
    await expect(create.getByRole('radio', { name: 'Selected agents' })).toHaveCount(0);
    await fillCreate(create);
    await advanceToOntology(create);
    await nextStep(create);
    await expect(create.getByText('Step 6 of 6')).toBeVisible();
    await expect(create.locator('p.hm-shell-muted', { hasText: 'No agents connected yet' })).toBeVisible();
    await create.getByRole('button', { name: 'Review space settings' }).click();
    await expect(create.getByLabel('Space settings')).toContainText('Agent access');
    await capture(page, `wizard-zero-access-${width}`);
    await create.getByRole('button', { name: 'Create space', exact: true }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(state.nativeCalls.map(call => call.tool)).toEqual(['space_create']);
    expect(state.grantCalls).toEqual([]);
  });
}

test('an unreadable setup inventory keeps the seven-step wizard with the disabled agent options', async ({ page }) => {
  const state = await prepare(page);
  state.flowFailure = true;
  await page.goto(`${ORIGIN}/#/spaces`);
  const create = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await expect(create.getByText('Step 1 of 7')).toBeVisible();
  await expect(create.locator('[aria-label="Setup steps"]')).toContainText('My agents');
  await fillCreate(create);
  await advanceToOntology(create);
  await nextStep(create);
  await expect(create.getByText('Step 6 of 7')).toBeVisible();
  await expect(create.getByRole('radio', { name: 'All eligible agents · 0' })).toBeDisabled();
  await expect(create.getByRole('radio', { name: 'Selected agents' })).toBeDisabled();
});

// #3362: the opening read gates the whole dialog, so it has a deadline: a read that never answers gives way to the
// unreadable-inventory wizard. The spec's hold keeps the read pending and the page clock is controlled: no real wait.
const OPENING_READ = `${ORIGIN}/api/auth17/browser/space-setup`;
async function openWithHeldRead(page) {
  await page.clock.install();
  const state = await prepare(page);
  state.flowGate = new Promise(resolve => { state.releaseFlow = resolve; });
  state.openingReads = []; state.cancelledReads = [];
  page.on('request', request => { if (request.url() === OPENING_READ) state.openingReads.push(request); });
  page.on('requestfailed', request => { if (request.url() === OPENING_READ) state.cancelledReads.push(request); });
  await page.goto(`${ORIGIN}/#/spaces`);
  const opener = page.getByRole('button', { name: 'Create space', exact: true }).first();
  const dialog = await openDialog(page, opener);
  await expect(dialog.getByText('Loading space setup…')).toBeVisible();
  await expect.poll(() => state.openingReads.length).toBe(1);
  return { state, dialog, opener };
}

test('an opening inventory read that never answers gives way to the seven-step wizard with the archive and import choices', async ({ page }) => {
  const { state, dialog } = await openWithHeldRead(page);
  // Still waiting short of the 8 s deadline.
  await page.clock.fastForward(6_000);
  await expect(dialog.getByText('Loading space setup…')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Continue', exact: true })).toBeDisabled();
  expect(state.cancelledReads).toHaveLength(0);
  await page.clock.fastForward(2_000);
  await expect(dialog.getByText('Step 1 of 7')).toBeVisible();
  await expect(dialog.getByText('Loading space setup…')).toHaveCount(0);
  await expect(dialog.locator('[aria-label="Setup steps"]')).toContainText('My agents');
  await expect(dialog.getByRole('button', { name: 'Continue', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('textbox', { name: 'Display name' })).toBeFocused();
  await expect.poll(() => state.cancelledReads.length).toBe(1);
  // The two choices that never needed the inventory are reachable.
  const startFrom = dialog.getByRole('radiogroup', { name: 'Start from' });
  await startFrom.getByRole('radio', { name: 'A complete archive' }).click();
  await expect(dialog.getByRole('textbox', { name: 'Original space ID', exact: true })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Import archive', exact: true })).toBeVisible();
  await startFrom.getByRole('radio', { name: 'Archive import status' }).click();
  await expect(dialog.getByRole('button', { name: 'Find import', exact: true })).toBeVisible();
  await startFrom.getByRole('radio', { name: 'An empty space' }).click();
  await fillCreate(dialog);
  await nextStep(dialog);
  await expect(dialog.getByText('Step 2 of 7')).toBeVisible();
  // Released late (no agent: it would make six steps), the read changes neither the step count nor the visible step.
  state.releaseFlow();
  await expect(dialog.getByText('Step 2 of 7')).toBeVisible();
  await dialog.getByRole('button', { name: 'Use instance default', exact: true }).click();
  await nextStep(dialog);
  await expect(dialog.getByText('Step 3 of 7')).toBeVisible();
  await expect(dialog.locator('[aria-label="Setup steps"]')).toContainText('My agents');
  expect(state.openingReads).toHaveLength(1);
});

test('an opening inventory read answered before the deadline decides the flow for good', async ({ page }) => {
  const { state, dialog } = await openWithHeldRead(page);
  await page.clock.fastForward(6_000);
  state.releaseFlow();
  await expect(dialog.getByText('Step 1 of 6')).toBeVisible();
  await page.clock.fastForward(60_000);
  await expect(dialog.getByText('Step 1 of 6')).toBeVisible();
  expect(state.cancelledReads).toHaveLength(0);
});

test('closing the dialog before the deadline cancels the opening read and the next opening has its own', async ({ page }) => {
  const { state, dialog, opener } = await openWithHeldRead(page);
  await page.clock.fastForward(5_000);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect.poll(() => state.cancelledReads.length).toBe(1);
  const again = await openDialog(page, opener);
  await expect.poll(() => state.openingReads.length).toBe(2);
  // Past the first opening's deadline, short of the second's: still loading.
  await page.clock.fastForward(5_000);
  await expect(again.getByText('Loading space setup…')).toBeVisible();
  expect(state.cancelledReads).toHaveLength(1);
  await page.clock.fastForward(3_000);
  await expect(again.getByText('Step 1 of 7')).toBeVisible();
});

// #3313: the Consolidation and Compaction steps mark the instance default and explain every option in plain words.
const UNEXPLAINED = /\bSHORT\b|\bMID\b|inference capacity|verified captures/;
const toRulesStep = async (page, dialog) => {
  await fillCreate(dialog);
  await nextStep(dialog);
  await dialog.getByRole('button', { name: 'Use instance default', exact: true }).click();
  await nextStep(dialog);
  // #3314: the zero-agent flow decision (step list and its total) settles with the opening read.
  await expect(dialog.locator('p.hm-shell-muted', { hasText: /^Step \d+ of \d+$/ })).toBeVisible();
};
async function expectMarkedAndExplained(group, [fallback, ...others]) {
  // Exactly one option carries the Recommended marker: the instance default, preselected when the step opens.
  await expect(group.getByText('Recommended', { exact: true })).toHaveCount(1);
  const preselected = group.getByRole('radio', { name: fallback[0] });
  await expect(preselected).toBeChecked();
  await expect(preselected).toHaveAccessibleName(/Recommended/);
  for (const [optionName, optionExplanation] of [fallback, ...others]) {
    const radio = group.getByRole('radio', { name: optionName });
    await expect(radio).toHaveCount(1);
    // Each explanation is announced with its option and is visible without any pointer.
    await expect(radio).toHaveAccessibleDescription(new RegExp(optionExplanation.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    await expect(group.getByText(optionExplanation)).toBeVisible();
  }
  await expect(group.getByText('Recommended', { exact: true })).toBeVisible();
}

test('the Consolidation and Compaction steps mark the instance default Recommended and explain each option', async ({ page }) => {
  const state = await prepare(page);
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await toRulesStep(page, dialog);
  // Step 3: Consolidation. The fixture's instance default is 20 notes.
  await expect(dialog.getByRole('heading', { name: 'Consolidation', exact: true })).toBeVisible();
  const consolidation = dialog.getByRole('radiogroup', { name: 'Automatic consolidation' });
  await expect(consolidation).toHaveAccessibleDescription(/Hivemind regularly organizes new notes into this space's memory files\. Each run uses your AI model\./);
  await expectMarkedAndExplained(consolidation, [
    [/^Instance default · 20 notes/, 'Runs after 20 new notes. The setting chosen for this instance.'],
    ['At a custom note count', 'Runs after the number of notes you choose. A lower number keeps memory fresher and uses the model more often.'],
    [/^Off · manual consolidation only/, 'Notes stay as they are until someone starts a consolidation by hand.'],
  ]);
  expect(await dialog.innerText()).not.toMatch(UNEXPLAINED);
  // The choice stays reachable with the keyboard alone, and the custom count field follows the custom option.
  await consolidation.getByRole('radio', { name: /^Instance default/ }).focus();
  await page.keyboard.press('ArrowDown');
  await expect(consolidation.getByRole('radio', { name: 'At a custom note count' })).toBeChecked();
  await expect(dialog.getByRole('spinbutton', { name: 'Eligible notes' })).toBeVisible();
  await consolidation.getByRole('radio', { name: /^Instance default/ }).click();
  await expect(dialog.getByRole('spinbutton', { name: 'Eligible notes' })).toHaveCount(0);
  await nextStep(dialog);
  // Step 4: Compaction, in a unit a new user reads, with the exact bytes beside it.
  await expect(dialog.getByRole('heading', { name: 'Compaction', exact: true })).toBeVisible();
  const compaction = dialog.getByRole('radiogroup', { name: 'Compaction target per file' });
  await expect(compaction).toHaveAccessibleDescription(/When a memory file grows past this size, Hivemind can shorten it and keep the earlier content\./);
  await expectMarkedAndExplained(compaction, [
    [/^Instance default · 35 KB \(35,000 bytes\)/, 'Files larger than 35 KB can be compacted. The setting chosen for this instance.'],
    ['Custom size', 'Choose the size, in bytes, above which a file can be compacted. A smaller size keeps files short and allows compaction more often.'],
  ]);
  const ingestion = dialog.getByRole('radiogroup', { name: 'Automatic ingestion into LONG' });
  await expect(ingestion).toHaveAccessibleDescription(/long-term searchable memory/);
  await expectMarkedAndExplained(ingestion, [
    [/^Instance default · On/, 'Removed content is added automatically. The setting chosen for this instance.'],
    [/^On$/, 'Removed content is added automatically after each compaction.'],
    [/^Off$/, 'Removed content is not added to long-term memory automatically.'],
  ]);
  const text = (await dialog.innerText()).replace('Automatic ingestion into LONG', '');
  expect(text).not.toMatch(UNEXPLAINED);
  expect(text).not.toMatch(/\bLONG\b/);
  // The wizard cannot see whether the instance runs automatic compaction (MID_AUTO_COMPACT), so no option promises it.
  expect(text).not.toMatch(/are compacted once|Hivemind shortens it/);
  await compaction.getByRole('radio', { name: 'Custom size' }).click();
  await expect(dialog.getByRole('spinbutton', { name: 'Target size in UTF-8 bytes' })).toBeVisible();
  await compaction.getByRole('radio', { name: /^Instance default/ }).click();
  // #3314: the review lines use the same plain words and the unit beside the bytes; the wizard
// runs six steps here, so walk every remaining Continue instead of counting them.
  while (await dialog.getByRole('button', { name: 'Continue', exact: true }).isVisible().catch(() => false)) await nextStep(dialog);
  // R1-F2: the walk loop keeps the step-count check of the counted version.
  await expect(dialog.getByText('Step 6 of 6')).toBeVisible();
  await dialog.getByRole('button', { name: 'Review space settings' }).click();
  const review = dialog.getByLabel('Space settings');
  await expect(review).toContainText('Automatic consolidation');
  await expect(review).toContainText('After 20 new notes');
  await expect(review).toContainText('Compaction target per file');
  await expect(review).toContainText('35 KB (35,000 bytes)');
  await expect(review).toContainText('Ingestion into long-term memory');
  expect(await review.innerText()).not.toMatch(/SHORT|MID|LONG|bytes per file|eligible notes/);
  expect(state.nativeCalls).toEqual([]);
});

test('an instance default of 0 notes reads as Off in the option and the review, and still submits the default', async ({ page }) => {
  const state = await prepare(page);
  state.shortThreshold = 0;
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await toRulesStep(page, dialog);
  const consolidation = dialog.getByRole('radiogroup', { name: 'Automatic consolidation' });
  const preselected = consolidation.getByRole('radio', { name: /^Instance default · Off/ });
  await expect(preselected).toBeChecked();
  await expect(preselected).toHaveAccessibleName(/Recommended/);
  await expect(preselected).toHaveAccessibleDescription(/Automatic consolidation is off for this instance: notes stay as they are until someone starts a consolidation by hand\./);
  expect(await consolidation.innerText()).not.toMatch(/\b0 (new )?notes/);
  // #3314: the zero-agent wizard runs six steps; walk every remaining Continue instead of counting.
  while (await dialog.getByRole('button', { name: 'Continue', exact: true }).isVisible().catch(() => false)) await nextStep(dialog);
  // R1-F2: the walk loop keeps the step-count check of the counted version.
  await expect(dialog.getByText('Step 6 of 6')).toBeVisible();
  await dialog.getByRole('button', { name: 'Review space settings' }).click();
  const review = dialog.getByLabel('Space settings');
  await expect(review).toContainText('Automatic consolidation');
  expect(await review.innerText()).not.toMatch(/After 0|0 new notes/);
  await expect(review.getByText('Off', { exact: true }).first()).toBeVisible();
  await sendCreate(dialog);
  await expect(dialog).toHaveCount(0);
  // #3721: a new space already follows the instance setting, so choosing the default sends nothing
  // (never a number or Off in its place).
  expect(state.setupCalls.map(call => call.arguments.threshold)).toEqual([]);
});

for (const [eligibility, reason] of [['not_allowlisted', 'This space is outside the instance allowlist.'],
    ['paused', 'The instance has paused automatic ingestion.']]) {
  test(`automatic ingestion paused (${eligibility}) keeps its banner unless ingestion is turned Off`, async ({ page }) => {
    const state = await prepare(page);
    state.archiveEligibility = eligibility;
    await page.goto(`${ORIGIN}/#/spaces`);
    const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
    await toRulesStep(page, dialog);
    await nextStep(dialog);
    const banner = dialog.getByText('Automatic ingestion is paused for this space', { exact: true });
    await expect(banner).toBeVisible();
    await expect(dialog).toContainText(reason);
    const ingestion = dialog.getByRole('radiogroup', { name: 'Automatic ingestion into LONG' });
    await expect(ingestion.getByRole('radio', { name: /^Instance default · Off/ })).toBeChecked();
    await ingestion.getByRole('radio', { name: /^On$/ }).click();
    await expect(banner).toBeVisible();
    await ingestion.getByRole('radio', { name: /^Off$/ }).click();
    await expect(banner).toHaveCount(0);
  });
}

test('an invalid or duplicate Space ID stays in the dialog with its values', async ({ page }) => {
  const state = await prepare(page);
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog, 'not valid!');
  await dialog.getByRole('textbox', { name: 'Description' }).fill('kept');
  await nextStep(dialog);
  await expect(dialog).toContainText('Use lowercase letters, digits and single hyphens.');
  await expect(dialog.getByRole('textbox', { name: 'Space ID' })).toBeFocused();
  expect(state.nativeCalls).toEqual([]);
  state.createResponse = () => ({ status: 'already_exists', message: 'Space billing-api already exists.' });
  await fillCreate(dialog);
  await sendCreate(dialog);
  await expect(dialog).toContainText('Space billing-api already exists.');
  await expect(dialog.getByRole('textbox', { name: 'Description' })).toHaveValue('kept');
  expect(state.nativeCalls).toHaveLength(1);
});

test('a second submission while one is pending sends nothing and cannot close the dialog', async ({ page }) => {
  const state = await prepare(page);
  let release; state.createGate = new Promise(resolve => { release = resolve; });
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await sendCreate(dialog);
  await expect(dialog.getByRole('button', { name: 'Creating…' })).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Creating…' }).click({ force: true }).catch(() => {});
  expect(state.nativeCalls).toHaveLength(1);
  release();
  await expect(dialog).toHaveCount(0);
  expect(state.nativeCalls).toHaveLength(1);
});

test('an answer that arrives after leaving the page is dropped', async ({ page }) => {
  const state = await prepare(page);
  let release; state.createGate = new Promise(resolve => { release = resolve; });
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await sendCreate(dialog);
  await page.evaluate(() => { location.hash = '#/configuration'; });
  await expect(page.getByRole('dialog', { name: 'Create space' })).toHaveCount(0);
  release();
  await page.evaluate(() => { location.hash = '#/spaces'; });
  await expect(page.getByRole('heading', { name: 'Spaces', exact: true })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByText('Space created')).toHaveCount(0);
  expect(state.nativeCalls).toHaveLength(1);
});

// #2942: right after a creation the catalog can refuse the refreshed list's first page with cursor_invalid. A browser
// session reads that first page again (bounded) and lists the new space; a refusal that persists is shown.
test('a first page refused right after the creation is read again and lists the space', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await prepare(page);
  state.listRefusals = 1;
  await page.goto(`${ORIGIN}/#/spaces`);
  const create = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await create.getByRole('textbox', { name: 'Display name' }).fill('Bílling API');
  await sendCreate(create);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('[data-space-row="billing-api"]')).toBeVisible();
  expect(state.lists.filter(list => list.present)).toEqual([{ present: true, cursor: false }, { present: true, cursor: false }]);
  expect(state.errors).toEqual([]);

  // A refusal that persists ends after two more reads of the first page, in the list's error.
  await page.goto(`${ORIGIN}/#/dashboard`);
  state.lists = []; state.listRefusals = 10;
  await page.goto(`${ORIGIN}/#/spaces`);
  await expect(page.locator('#spacesPage')).toContainText('The cursor is invalid or no longer applies');
  await expect.poll(() => state.lists.length).toBe(3);
  await page.waitForTimeout(1500);
  expect(state.lists).toHaveLength(3);
  await expect(page.locator('[data-space-row="billing-api"]')).toHaveCount(0);
});

test('an unsafe partial creation keeps the server recovery action and offers no retry', async ({ page }) => {
  const state = await prepare(page);
  const action = 'Inspect billing-api exactly & do not delete. Then space_delete(recover_access_grants=True).';
  state.createResponse = PARTIAL(false, action);
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await sendCreate(dialog);
  await expect(dialog).toContainText('Recovery required');
  await expect(dialog).toContainText('commit marker not confirmed');
  await expect(dialog).toContainText('recovery.retry_safe: false');
  await expect(dialog).toContainText(action);
  await expect(dialog).toContainText('This console never sends recover_access_grants');
  await expect(dialog).toContainText('No automatic cleanup or rollback was performed.');
  await expect(dialog.getByRole('button', { name: 'Admin recovery required' })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: /Retry/ })).toHaveCount(0);
  await expect(dialog.getByRole('list', { name: 'Values sent' }).or(dialog.getByLabel('Values sent'))).toContainText('billing-api');
  await page.waitForTimeout(400);
  expect(state.nativeCalls.map(call => call.tool)).toEqual(['space_create']);
  expect(JSON.stringify(state.nativeCalls)).not.toContain('"recover_access_grants"');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(state.nativeCalls).toHaveLength(1);
  await expect(page.getByText('Space created')).toHaveCount(0);
});

test('a retry-safe partial creation allows only an explicit identical retry', async ({ page }) => {
  const state = await prepare(page);
  state.createResponse = (_req, n) => n === 1 ? PARTIAL(true, 'Retry the identical request.')() :
    { status: 'created', space_id: 'billing-api', space_created_at: INCARNATION };
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await sendCreate(dialog);
  await expect(dialog).toContainText('Identical manual retry is permitted; no automatic retry was made.');
  await page.waitForTimeout(400);
  expect(state.nativeCalls).toHaveLength(1);
  await dialog.getByRole('button', { name: 'Retry with the same values' }).click();
  await expect(dialog).toHaveCount(0);
  expect(state.nativeCalls.map(call => call.tool)).toEqual(['space_create', 'space_create']);
  expect(state.nativeCalls[0].arguments).not.toHaveProperty('owner');
  expect(state.nativeCalls[1].arguments).toEqual(state.nativeCalls[0].arguments);
});

test('a step-up refusal opens its prompt over the dialog, which keeps its values and sends nothing again', async ({ page }) => {
  const state = await prepare(page);
  state.createResponse = () => ({ status: 'error', code: 'step_up_required' });
  await page.goto(`${ORIGIN}/#/spaces`);
  const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await fillCreate(dialog);
  await dialog.getByRole('textbox', { name: 'Description' }).fill('kept');
  await sendCreate(dialog);
  const prompt = page.getByRole('dialog').filter({ hasText: 'Create a space' }).filter({ hasNotText: 'Space ID' });
  await expect(prompt).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(prompt).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Confirm your identity to continue. Nothing was changed.');
  // #3314: Back walks back to the Details step; the zero-agent wizard's last step sits at position 5.
  const back = dialog.getByRole('button', { name: 'Back', exact: true });
  for (let i = 0; i < 6 && await back.isVisible().catch(() => false); i++) {
    await expect(back).toBeEnabled();
    await back.click();
  }
  await expect(dialog.locator('p.hm-shell-muted', { hasText: 'Step 1 of 6' })).toBeVisible();
  await expect(dialog.getByRole('textbox', { name: 'Description' })).toHaveValue('kept');
  expect(state.nativeCalls).toHaveLength(1);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(state.nativeCalls).toHaveLength(1);
});

// #1876 Dashboard reference gate: the dialog's states keep DS paint, 44px targets and fit every viewport.
for (const theme of ['light', 'dark']) for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
  test(`create dialog states keep the Dashboard coherence, ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await prepare(page);
    state.ontologies = ['general', 'software-development', 'legal'].map(name => ({ name, description: `${name} extraction model` }));
    state.createResponse = PARTIAL(false, 'Inspect billing-api exactly. Do not delete it.');
    await page.goto(`${ORIGIN}/#/spaces`);
    const dialog = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
    await fillCreate(dialog);
    await dialog.getByRole('textbox', { name: 'Description' }).fill('Team memory');
    await page.waitForFunction(() => document.getAnimations().every(a => a.playState !== 'running' || a.effect?.getComputedTiming().iterations === Infinity));
    await capture(page, `${width}-${theme}-create-disclosed`);
    // #3313: the Consolidation and Compaction steps, with their Recommended markers and explanations.
    await nextStep(dialog);
    await dialog.getByRole('button', { name: 'Use instance default', exact: true }).click();
    await nextStep(dialog);
    await expect(dialog.getByRole('radiogroup').getByText('Recommended', { exact: true })).toHaveCount(1);
    await capture(page, `${width}-${theme}-create-consolidation`);
    expect(await smallTouchTargets(page, '[role="dialog"] .hm-memory-choice label:has([role="radio"])', { chrome: true }), 'consolidation option 44px regions').toEqual([]);
    await nextStep(dialog);
    await expect(dialog.getByRole('radiogroup').getByText('Recommended', { exact: true })).toHaveCount(2);
    await capture(page, `${width}-${theme}-create-compaction`);
    // #3313: the marker is the Ontology step's badge: same DS element, classes and paint.
    const paint = badge => badge.evaluate(node => { const c = getComputedStyle(node);
      return { slot: node.dataset.slot, classes: node.className, font: c.fontSize + c.fontWeight, background: c.backgroundColor,
        color: c.color, radius: c.borderTopLeftRadius, padding: c.paddingLeft + c.paddingTop }; });
    const stepMarker = await paint(dialog.getByRole('radiogroup').getByText('Recommended', { exact: true }).first());
    expect(await smallTouchTargets(page, '[role="dialog"] .hm-memory-choice label:has([role="radio"])', { chrome: true }), 'compaction option 44px regions').toEqual([]);
    await nextStep(dialog);
    await expect(dialog.locator('#csOntologySetup').getByText('Recommended', { exact: true })).toBeVisible();
    expect(await paint(dialog.locator('#csOntologySetup').getByText('Recommended', { exact: true })), 'same marker as the Ontology step').toEqual(stepMarker);
    // #2878: the seven-step list of a browser session (hidden below 640px) keeps each reachable step's 44px region.
    expect(await smallTouchTargets(page, '[aria-label="Setup steps"] button:not([disabled])', { chrome: true }), 'step 44px regions').toEqual([]);
    await dialog.locator('[data-action="spaces-ontology-browse"]').click();
    await expect(page.locator('#csOntologyLibraryTitle')).toContainText('3 models');
    await capture(page, `${width}-${theme}-create-library`);
    await dialog.locator('[data-action="spaces-ontology-back"]').click();
    await sendCreate(dialog);
    await expect(dialog).toContainText('Recovery required');
    await capture(page, `${width}-${theme}-create-recovery`);
    const small = await smallTouchTargets(page, '[role="dialog"] button:not([disabled])', { chrome: true });
    expect(small, '44px pointer regions').toEqual([]);
  });
}

test('a legacy modal opened and closed earlier does not keep the dialog from closing', async ({ page }) => {
  const state = await prepare(page);
  await page.goto(`${ORIGIN}/#/spaces`);
  await expect(page.getByRole('button', { name: 'Create space', exact: true }).first()).toBeVisible();
  await page.evaluate(() => { showModal('Earlier modal', '<p>Done</p>', 'OK', async () => true); closeModal(); });
  const opener = page.getByRole('button', { name: 'Create space', exact: true }).first();
  const dialog = await openDialog(page, opener);
  await fillCreate(dialog, 'draft-space');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
  const again = await openDialog(page, opener);
  await again.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(again).toHaveCount(0);
  expect(state.nativeCalls).toEqual([]);
});

test('partial deletion stays visible and never navigates as success', async ({ page }) => {
  const state = await prepare(page); state.present = true; state.partial = true;
  await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
  await page.getByRole('button', { name: 'Delete space', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('textbox').fill('billing-api');
  await dialog.getByRole('button', { name: 'Delete space', exact: true }).click();
  await expect(dialog).toContainText('Deletion incomplete');
  await expect(page).toHaveURL(/billing-api\/settings$/);
  await capture(page, 'partial-deletion');
  expect(state.nativeCalls).toHaveLength(1);
});

// #3814: the tenant manager role offers Create space without operator authority; starting from an
// archive and deleting a space stay operator controls.
test('a tenant manager without operator authority creates an empty space only', async ({ page }) => {
  const state = await prepare(page, { operator: false, manager: true });
  await page.goto(`${ORIGIN}/#/spaces`);
  await expect(page.getByRole('heading', { name: 'Spaces', exact: true })).toBeVisible();
  const create = await openDialog(page, page.getByRole('button', { name: 'Create space', exact: true }).first());
  await expect(create.getByRole('radiogroup', { name: 'Start from' })).toHaveCount(0);
  await create.getByRole('textbox', { name: 'Display name' }).fill('Billing API');
  await sendCreate(create);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('[data-space-row="billing-api"]')).toBeVisible();
  expect(state.nativeCalls).toHaveLength(1);
  expect(state.errors).toEqual([]);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
  await expect(page.getByRole('button', { name: 'Delete space', exact: true })).toHaveCount(0);
});

test('a signed-in user without operator authority has no lifecycle controls', async ({ page }) => {
  const state = await prepare(page, { operator: false });
  await page.goto(`${ORIGIN}/#/spaces`);
  await expect(page.getByRole('heading', { name: 'Spaces', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Create space', exact: true })).toHaveCount(0);
  await page.goto(`${ORIGIN}/#/spaces/billing-api/settings`);
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
  await expect(page.getByRole('button', { name: 'Delete space', exact: true })).toHaveCount(0);
  await expect(page.locator('[data-space-base]').getByText('Read only', { exact: true })).toBeVisible();
  // #2240: the rights already read stay in place while a refresh is pending, so the badge beside the title never flashes.
  let release; state.infoGate = new Promise(resolve => { release = resolve; });
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).not.toHaveAttribute('data-read-status', 'ready');
  await expect(page.locator('[data-space-base]').getByText('Read only', { exact: true })).toBeVisible();
  await expect(page.getByText('Access unknown', { exact: true })).toHaveCount(0);
  release(); state.infoGate = null;
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'ready');
  await expect(page.locator('[data-space-base]').getByText('Read only', { exact: true })).toBeVisible();
  state.detailInfo = { status: 'error' };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'stale');
  // A failed refresh keeps the rights last read: still "Read only", never "Access unknown".
  await expect(page.locator('[data-space-base]').getByText('Read only', { exact: true })).toBeVisible();
  await expect(page.getByText('Access unknown', { exact: true })).toHaveCount(0);
  state.detailInfo = { status: 'error', code: 'access_denied' };
  await page.locator('#portalRefresh').click();
  await expect(page.locator('[data-space-base]')).toHaveAttribute('data-read-status', 'unauthorized');
  await expect(page.getByText('Space access unavailable', { exact: true })).toBeVisible();
  await expect(page.locator('[data-space-base]').getByText('Read only', { exact: true })).toHaveCount(0);
  expect(state.nativeCalls).toEqual([]);
});

// Browser sessions carry global read only. Unlike the legacy token batch cases
// in #1197, these cases exercise the per-space projection and human scope.
// The six viewports/themes also qualify the changed selected/dialog states.
for (const theme of ['light', 'dark']) for (const [width, height] of [[1440, 900], [768, 1024], [390, 844]]) {
  test(`browser bulk consolidation uses per-space manage, ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    await page.clock.install();
    const state = await prepare(page, { operator: false });
    state.bulkSpaces = [
      { space_id: 'managed-a', session_actions: ['manage', 'read', 'write'] },
      { space_id: 'readable', session_actions: ['read'] },
      { space_id: 'managed-b', session_actions: ['manage', 'read', 'write'] },
      { space_id: 'writable', session_actions: ['read', 'write'] },
      { space_id: 'unknown', consolidation: { space_id: 'unknown', lane_state: 'running', queued_count: 0,
        running_job: { job_id: 'observer', status: 'running' } } },
      { space_id: 'empty-projection', session_actions: [] },
    ];
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('[data-space-row]')).toHaveCount(6);
    const row = id => page.getByRole('row', { name: `Open ${id}`, exact: true });
    await expect(page.locator('#portalReadOnlyBadge')).toHaveCount(0);
    await expect(page.getByRole('columnheader', { name: 'Privilege', exact: true })).toBeVisible();
    for (const [id, label] of [['managed-a', 'Manage'], ['readable', 'Read'], ['writable', 'Read + write'],
      ['unknown', 'Unknown'], ['empty-projection', 'Unknown']]) {
      await expect(row(id).getByRole('cell', { name: label, exact: true })).toBeVisible();
    }
    const all = page.getByRole('checkbox', { name: 'Select all loaded spaces' });
    await expect(all).toBeVisible();
    for (const id of ['readable', 'writable', 'unknown', 'empty-projection']) {
      await expect(page.getByRole('checkbox', { name: `Select ${id}`, exact: true })).toHaveCount(0);
      await expect(page.getByRole('button', { name: `Consolidate ${id}`, exact: true })).toHaveCount(0);
    }
    await capture(page, `bulk-${width}-${theme}-ineligible-hover`, { kind: 'hover', target: '[data-space-row="readable"]' });
    await capture(page, `bulk-${width}-${theme}-ineligible-focus`, { kind: 'focus', target: '[data-space-row="readable"]' });
    await all.click();
    await expect(all).toHaveAttribute('aria-checked', 'true');
    const selection = page.getByRole('region', { name: 'Selected spaces' });
    await expect(selection).toContainText('2 selected');
    await capture(page, `bulk-${width}-${theme}-selected`);
    await selection.getByRole('button', { name: 'Consolidate', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Consolidate 2 spaces' });
    await expect(dialog.getByRole('combobox', { name: 'Notes to consolidate' })).toContainText('All agents');
    await dialog.getByRole('combobox', { name: 'Notes to consolidate' }).click();
    await expect(page.getByRole('option', { name: 'My notes', exact: true })).toHaveCount(0);
    await page.getByRole('option', { name: 'All agents', exact: true }).click();
    await capture(page, `bulk-${width}-${theme}-confirm`);
    await dialog.getByRole('button', { name: 'Consolidate 2 spaces', exact: true }).click();
    const results = page.getByRole('dialog', { name: 'Consolidation results' });
    await expect(results).toContainText('2 accepted');
    expect(state.nativeCalls.map(call => call.arguments)).toEqual([
      { space_id: 'managed-a', agent: '' }, { space_id: 'managed-b', agent: '' },
    ]);
    expect(state.nativeHeaders.every(headers => headers['x-hivemind-csrf'] === 'synthetic-csrf' && !headers.authorization)).toBe(true);
    await results.getByText('Close', { exact: true }).click();

    // A row's confirmation/completion must preserve unrelated selections.
    await page.getByRole('checkbox', { name: 'Select managed-b', exact: true }).click();
    await page.getByRole('button', { name: 'Consolidate managed-a', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Consolidate 1 space' })).toBeVisible();
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(page.getByRole('checkbox', { name: 'Select managed-b', exact: true })).toBeChecked();
    await expect(page.getByRole('checkbox', { name: 'Select managed-a', exact: true })).not.toBeChecked();
    state.bulkUnconfirmed = true;
    await page.getByRole('button', { name: 'Consolidate managed-a', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Consolidate 1 space', exact: true }).click();
    await expect(results).toContainText('1 unknown');
    await expect(results.locator('[data-outcome="unknown"] [data-slot="lozenge"]')).toHaveText('Unknown');
    await expect(results.getByRole('link', { name: 'View jobs' })).toBeVisible();
    expect(await smallTouchTargets(page, '#spacesBatch a')).toEqual([]);
    await capture(page, `bulk-${width}-${theme}-unknown`);
    await results.getByText('Close', { exact: true }).click();
    await expect(selection).toContainText('1 selected');
    await expect(page.getByRole('checkbox', { name: 'Select managed-b', exact: true })).toBeChecked();
    await selection.getByRole('button', { name: 'Consolidate', exact: true }).click();
    state.bulkSpaces = state.bulkSpaces.map(space => ({ ...space, session_actions: ['read'] }));
    const poll = Promise.withResolvers();
    state.bulkListGate = poll.promise;
    const request = page.waitForRequest(request => {
      if (!request.url().endsWith('/api/tool')) return false;
      const body = request.postDataJSON();
      return body.tool === 'space_list' && body.arguments.include_counts === false;
    });
    // Only the live activity timer reads while the confirmation is open.
    await page.clock.fastForward(61_000);
    await request;
    // Pending background activity reads leave the last reported access in place.
    await expect(page.locator('[data-space-row="managed-a"]').getByText('Manage', { exact: true })).toBeVisible();
    poll.resolve();
    state.bulkListGate = null;
    const withdrawn = page.getByRole('dialog', { name: 'Consolidate 1 space' });
    await expect(withdrawn).toContainText('All agents requires manage');
    await withdrawn.getByRole('combobox', { name: 'Notes to consolidate' }).click();
    await expect(page.getByRole('option', { name: 'All agents', exact: true })).toHaveAttribute('aria-disabled', 'true');
    await page.keyboard.press('Escape');
    await capture(page, `bulk-${width}-${theme}-withdrawn`);
    await withdrawn.getByRole('button', { name: 'Consolidate 1 space', exact: true }).click();
    await expect(withdrawn).toContainText('The list changed');
    await withdrawn.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(all).toHaveCount(0);
    await expect(selection).toHaveCount(0);
    await expect(row('managed-a').getByRole('cell', { name: 'Read', exact: true })).toBeVisible();
    await expect(row('managed-b').getByRole('cell', { name: 'Read', exact: true })).toBeVisible();
    let resumeList;
    state.bulkListGate = new Promise(resolve => { resumeList = resolve; });
    state.bulkListFailure = true;
    await page.locator('#spacesRefreshBtn').click();
    await expect(page.getByRole('table', { name: 'Spaces', exact: true })).toHaveAttribute('aria-busy', 'true');
    await expect(row('managed-a').getByRole('cell', { name: 'Unknown', exact: true })).toBeVisible();
    resumeList();
    await expect(page.getByText('Space list temporarily unavailable', { exact: true })).toBeVisible();
    await expect(row('managed-a').getByRole('cell', { name: 'Unknown', exact: true })).toBeVisible();
    await capture(page, `bulk-${width}-${theme}-access-stale`);
    state.bulkListFailure = false;
    await page.locator('#spacesRefreshBtn').click();
    await expect(row('managed-a').getByRole('cell', { name: 'Read', exact: true })).toBeVisible();
    await expect(all).toHaveCount(0);
    expect(state.nativeCalls).toHaveLength(3);
    expect(state.errors).toEqual([]);
  });

  test(`large bulk consolidation uses compact result rows, ${width} ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.addInitScript(theme => localStorage.setItem('hivemind.portal.theme', theme), theme);
    const state = await prepare(page, { operator: false });
    state.bulkSpaces = Array.from({ length: 38 }, (_, index) => ({
      space_id: index === 0 && width === 390 ? 'a-long-team-memory-space-for-a-shared-consolidation-workflow'
        : `team-memory-${String(index).padStart(2, '0')}`,
      session_actions: ['manage', 'read', 'write'],
    }));
    // Hold one submission to inspect the running dialog with both queued and waiting rows.
    const queuedCount = 8;
    const gate = Promise.withResolvers();
    await page.route(`${ORIGIN}/api/tool`, async route => {
      const req = route.request().postDataJSON();
      if (req.tool === 'bank_consolidate' && req.arguments.space_id === state.bulkSpaces[queuedCount].space_id) await gate.promise;
      await route.fallback();
    });
    await page.goto(`${ORIGIN}/#/spaces`);
    await expect(page.locator('[data-space-row]')).toHaveCount(38);
    await page.getByRole('checkbox', { name: 'Select all loaded spaces' }).click();
    await page.getByRole('region', { name: 'Selected spaces' }).getByRole('button', { name: 'Consolidate', exact: true }).click();
    const confirmation = page.getByRole('dialog', { name: 'Consolidate 38 spaces' });
    await confirmation.getByRole('button', { name: 'Consolidate 38 spaces', exact: true }).click();

    const assertRowLayout = async table => {
      const layout = await table.evaluate(table => {
        const scroller = table.parentElement;
        const rows = Array.from(table.tBodies[0].rows);
        const overlaps = rows.filter((row, index) => {
          const { bottom } = row.getBoundingClientRect();
          const nextTop = rows[index + 1]?.getBoundingClientRect().top ?? Infinity;
          return Array.from(row.cells).some(cell => Array.from(cell.children)
            .some(child => child.getBoundingClientRect().bottom > Math.min(bottom, nextTop) + 1));
        }).map(row => row.dataset.batchSpace);
        return { overlaps, tallestRow: Math.ceil(Math.max(...rows.map(row => row.getBoundingClientRect().height))),
          verticalScroll: scroller.scrollHeight > scroller.clientHeight, horizontalOverflow: scroller.scrollWidth > scroller.clientWidth };
      });
      expect(layout).toMatchObject({ overlaps: [], verticalScroll: true, horizontalOverflow: false });
      expect(layout.tallestRow).toBeLessThanOrEqual(32);
    };
    try {
      const running = page.getByRole('dialog', { name: 'Starting 38 spaces…' });
      const table = running.getByRole('table', { name: 'Result per space' });
      await expect(table).toHaveAttribute('data-slot', 'table');
      await expect(table.locator('[data-outcome="queued"]')).toHaveCount(queuedCount);
      await expect(table.locator('[data-outcome="pending"]')).toHaveCount(state.bulkSpaces.length - queuedCount);
      await expect(running).toHaveAccessibleDescription(/Completion is tracked separately\./);
      await expect(table).not.toContainText('Accepted, not completed.');
      await expect(running.getByRole('button', { name: 'Working…' })).toBeDisabled();
      await capture(page, `bulk-${width}-${theme}-many-running`);
      await assertRowLayout(table);
      if (width === 390) {
        const longName = table.locator('[data-slot="truncated-text"]').first();
        await expect(longName).toHaveAttribute('tabindex', '0');
        await running.locator('[data-slot="dialog-panel"]').focus();
        await page.keyboard.press('Tab');
        await expect(table).toBeFocused();
        await page.keyboard.press('Tab');
        await expect(longName).toBeFocused();
        await expect(page.locator('[data-slot="truncated-text-popup"]')).toHaveText(state.bulkSpaces[0].space_id);
      }
    } finally {
      gate.resolve();
    }

    const results = page.getByRole('dialog', { name: 'Consolidation results' });
    const table = results.getByRole('table', { name: 'Result per space' });
    await expect(table.locator('[data-outcome="queued"]')).toHaveCount(38);
    await expect(results).toHaveAccessibleDescription(/^38 accepted\./);
    await assertRowLayout(table);
    await results.locator('[data-slot="dialog-panel"]').focus();
    await page.keyboard.press('Tab');
    await expect(table).toBeFocused();
    const scroller = results.locator('[data-slot="table-container"]');
    await expect(scroller).toHaveCSS('outline-style', 'solid');
    await page.keyboard.press('PageDown');
    await expect.poll(() => scroller.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
    await page.keyboard.press('End');
    const lastSpace = table.getByText('team-memory-37', { exact: true });
    await expect(lastSpace).toBeInViewport({ ratio: 1 });
    await expect(table.getByRole('columnheader', { name: 'Status' })).toBeInViewport({ ratio: 1 });
    if (width !== 390) {
      await page.keyboard.press('Tab');
      await expect(results.getByRole('button', { name: 'Close', exact: true }).last()).toBeFocused();
    }
    await capture(page, `bulk-${width}-${theme}-many-results`);
    await results.getByRole('button', { name: 'Close', exact: true }).last().click();
    await expect(results).toBeHidden();
    expect(state.errors).toEqual([]);
  });
}
