// #1682 changed-UI evidence: Account (`#/account`) and Users & Groups (`#/identity`) are routed
// screens of the Portal shell, on the real built bundle and the shared browser-session fake
// (fixtures/single-login-1593.mjs). The sign-in card only signs in. The native identity client itself
// (mutations, roles, one-time secrets) keeps its proof in admin_identity_access_713.spec.mjs.
import { playwrightTimeout } from './timeout-budget.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { REACT_ENTRY } from './fixtures/portal-entry.mjs';
import { GOOGLE, access, harness, id, navLink, noHorizontalScroll, noOperatorSetup, operator, overlayHidden, session, settle, views } from './fixtures/single-login-1593.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { closeUser, drawerActions, openUser, userDrawer, userRow, usersTable } from './fixtures/user-drawer.mjs';

import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { BILLING, DESIGN, operations, operatorAccess, serveMemoryOperations } from './fixtures/memory-operations.mjs';

test.skip(!REACT_ENTRY, 'The rollback shell has no routed identity screens.');

for (const view of views.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`1995 Users display name at ${view.width}x${view.height} ${theme}`, async ({ page }, info) => {
    const revision = '2026-11-07T08:00:00.000000Z';
    const next = '2026-11-07T08:01:00.000000Z';
    const target = { user_id: id(10), display_email: 'member@example.org', display_name: null,
      display_name_revision: revision, status: 'active', deployment_grant_id: null, sign_in: {}, effective_rights: [] };
    await harness(page, theme, { session: operator(), access: { ...access(true), users: [target] } });
    const requests = [];
    await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
      const body = route.request().postDataJSON();
      requests.push(body);
      target.display_name = body.request.display_name;
      target.display_name_revision = next;
      return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
    });
    await page.setViewportSize(view);
    await page.goto(`${ORIGIN}/#/identity/users`);
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
    // The name is edited from the user's drawer (#2228); the edit form is a dialog over it.
    const drawer = userDrawer(page, 'member@example.org');
    const open = async () => {
      if (!await drawer.isVisible()) await openUser(page, 'member@example.org');
      await drawer.getByRole('button', { name: 'Edit name', exact: true }).click();
    };
    await open();
    const dialog = page.getByRole('dialog', { name: 'Edit name', exact: true });
    const input = dialog.getByRole('textbox', { name: 'Name', exact: true });
    await expect(dialog.getByText('member@example.org', { exact: true })).toBeVisible();
    await expect(input).toHaveValue('');
    await input.fill('Camille Durand');
    await noHorizontalScroll(page);
    const label = `1995-users-${view.width}x${view.height}-${theme}`;
    const proof = process.env.HIVEMIND_QA1995_USERS_DIR;
    if (proof) fs.mkdirSync(proof, { recursive: true });
    await dialog.screenshot({ path: proof ? path.join(proof, `${label}.png`) : info.outputPath(`${label}.png`) });
    expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
    await compareDashboardDesignSystem(page, label, null, {
      scope: '[role="dialog"] .hm-coss', minimum: 2, outputDir: proof,
    });
    await input.focus();
    await page.keyboard.press('Enter');
    await expect(dialog).toHaveCount(0);
    expect(requests).toHaveLength(1);
    expect(requests[0]).toMatchObject({ route: 'reductions', request: {
      tag: 'user_display_name_set', user_id: target.user_id, display_name: 'Camille Durand', expected_revision: revision,
    } });
    await open();
    await expect(input).toHaveValue('Camille Durand');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    expect(requests).toHaveLength(1);
  });
}

test('Users manages email and deployment operator access, then retains a deleted account', async ({ page }) => {
  const revision = '2026-11-07T08:00:00.000000Z';
  const nextRevision = '2026-11-07T08:01:00.000000Z';
  const grantId = id(41);
  const user = (user_id, display_email, status = 'active', deployment_grant_id = null) => ({
    user_id, display_email, status, deployment_grant_id, email_revision: revision, sign_in: {}, effective_rights: [],
  });
  const owner = user(id(2), 'owner@example.org', 'active', id(40));
  const target = user(id(10), 'member@example.org');
  target.sign_in = { local: 'active' };
  const state = await harness(page, 'dark', { session: operator(), access: {
    ...access(true), users: [owner, target,
      user(id(11), 'pending@example.org', 'pending'), user(id(12), 'suspended@example.org', 'suspended')],
  } });
  const posted = [];
  let conflict = true;
  let deleteUnconfirmed = true;
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON();
    posted.push(body);
    if (body.request.tag === 'user_email_set' && conflict) {
      conflict = false;
      target.email_revision = nextRevision;
      return route.fulfill({ status: 503, json: { error: 'control_conflict' } });
    }
    if (body.request.tag === 'user_email_set') {
      if (body.request.email === 'unconfirmed@example.org') {
        if (owner.display_email === body.request.email) {
          return route.fulfill({ status: 503, json: { error: 'control_conflict' } });
        }
        owner.display_email = body.request.email;
        return route.fulfill({ status: 503, json: { error: 'control_state' } });
      }
      target.display_email = body.request.email;
    }
    if (body.route === 'deployment-grants') target.deployment_grant_id = grantId;
    if (body.request.tag === 'grant_remove') target.deployment_grant_id = null;
    if (body.request.terminal_status === 'deleted') {
      if (deleteUnconfirmed) {
        deleteUnconfirmed = false;
        return route.fulfill({ status: 503, json: { error: 'control_state' } });
      }
      target.status = 'deleted';
    }
    return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
  });
  await page.setViewportSize(views[2]);
  await page.goto(`${ORIGIN}/#/identity/users`);
  // A user is managed in the drawer of its row (#2228): the same requests and availability rules as the former row menu.
  const table = usersTable(page);
  const row = email => userRow(page, email);
  const dialog = name => page.getByRole('dialog', { name, exact: true });
  const section = (drawer, name) => drawer.getByRole('region', { name, exact: true });
  await expect(table).toBeVisible();
  await expect(table.getByRole('columnheader', { name: 'Actions' })).toHaveCount(0);
  await noHorizontalScroll(page);
  await expect(row('owner@example.org')).toContainText('Deployment operator');
  let drawer = await openUser(page, 'owner@example.org');
  await expect(drawer.getByRole('button', { name: 'Edit email', exact: true })).toBeVisible();
  await expect(drawer.getByRole('button', { name: 'Revoke operator access…', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Delete user…', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Suspend user…', exact: true })).toHaveCount(0);
  await expect(section(drawer, 'Deployment role')).toContainText('Deployment operator');
  await closeUser(page, drawer);
  drawer = await openUser(page, 'pending@example.org');
  await expect(drawer.getByRole('button', { name: 'Grant operator access…', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Delete user…', exact: true })).toBeVisible();
  await drawer.getByRole('button', { name: 'Edit email', exact: true }).click();
  const pendingEdit = dialog('Edit user email');
  await expect(pendingEdit).toContainText('claim this account');
  await pendingEdit.getByRole('button', { name: 'Cancel' }).click();
  await expect(pendingEdit).toHaveCount(0);
  await closeUser(page, drawer);
  drawer = await openUser(page, 'suspended@example.org');
  await expect(drawer.getByRole('button', { name: 'Grant operator access…', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Delete user…', exact: true })).toBeVisible();
  await expect(drawer.getByRole('button', { name: 'Suspend user…', exact: true })).toHaveCount(0);
  await closeUser(page, drawer);

  const openEdit = async (email = 'member@example.org', replacement = 'renamed@example.org') => {
    if (!await userDrawer(page, email).isVisible()) await openUser(page, email);
    await userDrawer(page, email).getByRole('button', { name: 'Edit email', exact: true }).click();
    const edit = dialog('Edit user email');
    await expect(edit.getByRole('textbox', { name: 'Email' })).toHaveValue(email);
    await edit.getByRole('textbox', { name: 'Email' }).fill(replacement);
    await edit.getByRole('button', { name: 'Save email' }).click();
    return edit;
  };
  const edit = await openEdit();
  // A refusal shows in the form; the drawer stays open under it.
  await expect(edit.getByRole('alert')).toContainText('Email change refused');
  await expect(edit.getByRole('textbox', { name: 'Email' })).toHaveValue('renamed@example.org');
  await edit.getByRole('button', { name: 'Cancel' }).click();
  await expect(userDrawer(page, 'member@example.org')).toBeVisible();
  await expect(await openEdit()).toHaveCount(0);
  // The drawer follows its user: its title is the new address.
  drawer = userDrawer(page, 'renamed@example.org');
  await expect(drawer).toBeVisible();

  await drawer.getByRole('button', { name: 'Grant operator access…', exact: true }).click();
  const grant = dialog('Grant operator access');
  await expect(grant).toContainText('entire deployment');
  await expect(grant).toContainText('sign out and sign in again');
  await grant.getByRole('textbox', { name: 'Purpose' }).fill('Manage the instance');
  await grant.getByRole('button', { name: 'Grant operator access' }).click();
  await expect(section(drawer, 'Deployment role')).toContainText('Deployment operator');

  const confirm = async (item, title) => {
    await drawer.getByRole('button', { name: item, exact: true }).click();
    const modal = dialog(title);
    const button = modal.getByRole('button', { name: 'Confirm change' });
    await expect(button).toBeDisabled();
    await modal.getByRole('checkbox').check();
    await button.click();
    await expect(modal).toHaveCount(0);
  };
  await confirm('Revoke operator access…', 'Revoke operator access');
  await expect(section(drawer, 'Deployment role')).not.toContainText('Deployment operator');
  await expect(section(drawer, 'Deployment role')).toContainText('Not an operator');
  await confirm('Delete user…', 'Delete user');
  // The first delete has an unconfirmed result: the account is still active and nothing is resent blindly.
  await expect(section(drawer, 'Profile')).toContainText('Active');
  await page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true }).click();
  await expect(section(drawer, 'Profile')).toContainText('Deleted');
  await expect(section(drawer, 'Sign-in')).not.toContainText('Local password + TOTP');
  // A deleted user offers nothing but the merge of its reserved address (#2747).
  expect(await drawerActions(drawer)).toEqual(['Merge…']);
  await closeUser(page, drawer);
  await expect(row('renamed@example.org')).toContainText('Deleted');
  await expect(row('renamed@example.org')).not.toContainText('Local password + TOTP');
  await noHorizontalScroll(page);
  expect(posted.slice(0, -1).map(({ route, request }) => ({ route, request }))).toEqual([
    { route: 'reductions', request: { tag: 'user_email_set', user_id: id(10), email: 'renamed@example.org', expected_revision: revision } },
    { route: 'reductions', request: { tag: 'user_email_set', user_id: id(10), email: 'renamed@example.org', expected_revision: nextRevision } },
    { route: 'deployment-grants', request: { target_kind: 'user', target_id: id(10), purpose: 'Manage the instance' } },
    { route: 'reductions', request: { tag: 'grant_remove', grant_kind: 'deployment', grant_id: grantId } },
    { route: 'reductions', request: { tag: 'principal_reduce', principal_kind: 'user', principal_id: id(10), terminal_status: 'deleted' } },
  ]);
  expect(posted.at(-1)).toEqual(posted.at(-2));
  expect(new Set(posted.map(action => action.parent_request_id)).size).toBe(posted.length - 1);

  // A receipt conflict on a retry can be evidence of an earlier commit. Keep
  // the same request tracked until the operator inspects the refreshed row.
  await expect(await openEdit('owner@example.org', 'unconfirmed@example.org')).toHaveCount(0);
  const retry = page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true });
  await retry.click();
  await expect(page.getByRole('alert')).toContainText('requires recovery');
  await expect(retry).toBeVisible();
  expect(posted.at(-1)).toEqual(posted.at(-2));
  await closeUser(page, userDrawer(page, 'owner@example.org'));
  await page.getByRole('button', { name: 'Refresh access', exact: true }).click();
  await expect(row('unconfirmed@example.org')).toBeVisible();
});

for (const view of views.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`2747 Users merges a duplicate account at ${view.width}x${view.height} ${theme}`, async ({ page }, info) => {
    const revision = '2026-11-07T08:00:00.000000Z';
    const user = (user_id, display_email, status = 'active') => ({ user_id, display_email, status, deployment_grant_id: null,
      email_revision: revision, display_name_revision: revision, merged_into_user_id: null, sign_in: {}, effective_rights: [] });
    const duplicate = user(id(10), 'duplicate@claude.example');
    const owner = { ...user(id(2), 'owner@example.org'), deployment_grant_id: id(40) };
    await harness(page, theme, { session: operator(), access: { ...access(true),
      users: [owner, duplicate, user(id(11), 'member@example.org'), user(id(12), 'suspended@example.org', 'suspended')] } });
    const requests = [];
    await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
      const body = route.request().postDataJSON();
      requests.push(body);
      if (requests.length === 1) return route.fulfill({ status: 503, json: { error: 'control_conflict' } });
      duplicate.status = 'deleted'; duplicate.merged_into_user_id = body.request.into_user_id;
      return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
    });
    await page.setViewportSize(view);
    await page.goto(`${ORIGIN}/#/identity/users`);
    // Not on one's own account: the operator would retire the session's own user.
    const own = await openUser(page, 'owner@example.org');
    await expect(own.getByRole('button', { name: 'Merge…', exact: true })).toHaveCount(0);
    await closeUser(page, own);
    const drawer = await openUser(page, 'duplicate@claude.example');
    await drawer.getByRole('button', { name: 'Merge…', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Merge account', exact: true });
    const submit = dialog.getByRole('button', { name: 'Merge account', exact: true });
    await expect(dialog).toContainText('permanently deleted');
    await expect(dialog).toContainText('Personal-space notes are not moved');
    await expect(submit).toBeDisabled();
    await dialog.getByRole('combobox', { name: 'Account to keep' }).click();
    // Only active accounts other than the retired one can be kept.
    await expect(page.getByRole('option')).toHaveText(['owner@example.org', 'member@example.org']);
    await page.getByRole('option', { name: 'member@example.org', exact: true }).click();
    await expect(submit).toBeDisabled();
    await dialog.getByRole('checkbox').check();
    await noHorizontalScroll(page);
    expect(await smallTouchTargets(page, '[role="dialog"] button')).toEqual([]);
    const label = `2747-merge-${view.width}x${view.height}-${theme}`;
    const proof = process.env.HIVEMIND_QA2747_DIR;
    if (proof) fs.mkdirSync(proof, { recursive: true });
    const shot = name => page.screenshot({ path: proof ? path.join(proof, `${name}.png`) : info.outputPath(`${name}.png`), animations: 'disabled' });
    await shot(label);
    await compareDashboardDesignSystem(page, label, null, { scope: '[role="dialog"] .hm-coss', minimum: 2, ...(proof ? { outputDir: proof } : {}) });
    await submit.click();
    // A refusal shows in the form and tracks nothing; the same choice can be sent again.
    await expect(dialog.getByRole('alert')).toContainText('cannot be merged as they stand now');
    await submit.click();
    await expect(dialog).toHaveCount(0);
    await expect(drawer.getByRole('region', { name: 'Profile', exact: true })).toContainText('Deleted');
    // The action survives, so a wrong choice is corrected from the same place, and focus returns to it.
    await expect(drawer.getByRole('button', { name: 'Merge…', exact: true })).toBeFocused();
    await expect(drawer.getByRole('region', { name: 'Profile', exact: true })).toContainText('Claude connects this address as member@example.org.');
    await shot(`${label}-after`);
    expect(requests.map(({ route, request }) => ({ route, request }))).toEqual(Array(2).fill({ route: 'reductions', request: {
      tag: 'user_merge', user_id: id(10), into_user_id: id(11), expected_revision: revision, expected_into_user_id: null } }));
    expect(requests[0].parent_request_id).not.toBe(requests[1].parent_request_id);
    // Correcting it offers the other accounts only.
    await drawer.getByRole('button', { name: 'Merge…', exact: true }).click();
    await dialog.getByRole('combobox', { name: 'Account to keep' }).click();
    await expect(page.getByRole('option')).toHaveText(['owner@example.org']);
  });
}

const EVIDENCE = path.join(ROOT, '.artifacts/identity-routes-1682');
const hash = page => page.evaluate(() => location.hash);
// Back/Forward settle once the traversal's popstate has run and the hashchange task queued with it has followed.
const traverse = (page, delta) => page.evaluate(delta => new Promise(resolve => {
  addEventListener('popstate', () => setTimeout(resolve, 0), { once: true }); history.go(delta);
}), delta);
const withDelegation = () => ({ ...access(false), groups: [{ group_id: '00000000-0000-4000-8000-000000000003', display_name: 'Research team', status: 'active', source: 'local', can_manage_members: false }] });

// Every screen of the shell keeps its chrome: sidebar, header, breadcrumb-free page, theme, session.
async function inShell(page) {
  await overlayHidden(page);
  await expect(page.locator('#loginOverlay')).toBeAttached();
  // Below 1024px the navigation, with the identity block, is a drawer (closed here).
  if (await page.evaluate(() => innerWidth >= 1024)) await expect(page.locator('#identityBlock')).toContainText('owner@example.org');
  await expect(page.locator('#portalTopbar')).toBeVisible();
  await expect(page.locator('#identityPage')).toBeVisible();
  expect(await page.locator('#loginToken').isVisible()).toBe(false);
}

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`Account and Users & Groups render inside the shell ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    const state = await harness(page, theme, { session: operator(), access: access(true) });
    await page.goto(`${ORIGIN}/#/account`);
    await inShell(page);
    await expect(page.getByRole('heading', { name: 'Account', exact: true })).toBeVisible();
    await expect(page.locator('#identityPage').getByText('Your account', { exact: true })).toHaveCount(0);
    await expect(page.getByRole('tab', { name: 'Personal space', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('tab', { name: 'Security', exact: true })).toBeVisible();
    await expect(page.locator('#identityPage')).toContainText('owner@example.org');
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `account-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    await page.getByRole('tab', { name: 'Security', exact: true }).click();
    // #1741: Security is grouped by sign-in method and session termination, as DS sections.
    for (const name of ['Sign-in', 'Sessions']) await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `account-security-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });

    // The operator entry sits in Platform Ops and opens the operator's screen.
    // #3317: the section's name is the accessible name of the list that holds the entry.
    const entry = await navLink(page, 'Users & Groups');
    await expect(page.getByRole('list', { name: 'Platform Ops', exact: true }).getByRole('link', { name: 'Users & Groups', exact: true })).toBeVisible();
    await entry.click();
    await expect.poll(() => hash(page)).toBe('#/identity');
    await inShell(page);
    await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toBeVisible();
    await expect(page.locator('#identityPage .hm-config-eyebrow')).toHaveText('Platform Ops');
    await expect(page.locator('#identityPage [data-slot="banner-title"]')).toHaveText('Users & Groups');
    await expect(page.getByText('Deployment operator session')).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveAttribute('aria-selected', 'true');
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `identity-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    // #2189: four tabs of Users & Groups, in this order. Tenants is not a tab any more: it has its own Platform Ops
    // item; nor is Projects and rights (#2195): the operator manages projects in Memory Operations.
    await expect(page.getByRole('tablist', { name: 'Identity administration', exact: true }).getByRole('tab'))
      .toHaveText(['Users', 'Agents and credentials', 'Groups', 'Identity providers']);
    await expect(page.getByRole('tab', { name: 'Tenants', exact: true })).toHaveCount(0);
    await expect(page.getByRole('tab', { name: 'Projects and rights', exact: true })).toHaveCount(0);
    for (const tab of ['Agents and credentials', 'Groups', 'Identity providers']) {
      await page.getByRole('tab', { name: tab, exact: true }).click();
      await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true');
    }
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `identity-agents-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    // The Platform Ops group lists both items; Tenants opens its own screen without tabs.
    await (await navLink(page, 'Tenants')).click();
    await expect.poll(() => hash(page)).toBe('#/operator/tenants');
    await inShell(page);
    await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
    await expect(page.getByRole('tab')).toHaveCount(0);
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `tenants-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    // #2195: Memory Operations, the group's last item, opens its own screen without tabs either.
    await serveMemoryOperations(page, {});
    await (await navLink(page, 'Memory Operations')).click();
    await expect.poll(() => hash(page)).toBe('#/operator/memory');
    await inShell(page);
    await expect(page.getByRole('heading', { level: 1, name: 'Memory Operations', exact: true })).toBeVisible();
    await expect(page.locator('#identityPage .hm-config-eyebrow')).toHaveText('Platform Ops');
    await expect(page.getByRole('table', { name: 'Spaces by project', exact: true })).toBeVisible();
    await settle(page);
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `memory-operations-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    expect(state.portal.unexpected).toEqual([]);
  });
}

test('a promoted user sees a sign-in reminder while their current session remains ordinary', async ({ page }) => {
  const state = await harness(page, 'dark', { session: session({ session_id: id(30) }), access: access(false) });
  await page.route(`${ORIGIN}/api/auth17/browser/activity`, route => route.fulfill({ json: {
    expires_at_utc: state.session.expires_at_utc, operator_sign_in_required: true,
  } }));
  await page.setViewportSize(views[2]);
  await page.goto(`${ORIGIN}/#/account`);
  await inShell(page);
  const reminder = page.getByText('Sign out and sign in again to activate your operator access.', { exact: true });
  await expect(reminder).toHaveCount(0);
  await page.keyboard.press('Tab');
  await expect(reminder).toBeVisible();
  await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  await noHorizontalScroll(page);
  state.session = { ...operator(), session_id: id(31), operator_sign_in_required: false };
  state.access = access(true);
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(reminder).toHaveCount(0);
  await expect(await navLink(page, 'Users & Groups')).toBeVisible();
});

test('rights decide visibility: a user sees Account only, and the operator route sends them there', async ({ page }) => {
  await harness(page, 'light', { session: session(), access: access(false) });
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await navLink(page, 'Home');
  await expect(page.getByRole('link', { name: 'Account', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Tenants', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Memory Operations', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Access', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  await page.evaluate(() => { location.hash = '#/identity/users'; });
  await expect.poll(() => hash(page)).toBe('#/account');
  await inShell(page);
  await expect(page.getByRole('heading', { name: 'Account', exact: true })).toBeVisible();
  // Their own agents and credentials are theirs to manage; the operator's tabs do not exist.
  await expect(page.getByRole('tab', { name: 'Agents', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveCount(0);
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveCount(0);
  // An operator-only sub-route keeps the tab the person can use.
  await page.evaluate(() => { location.hash = '#/identity/agents'; });
  await expect.poll(() => hash(page)).toBe('#/account/agents');
  await expect(page.getByRole('tab', { name: 'Agents', exact: true })).toHaveAttribute('aria-selected', 'true');
  // Groups the person belongs to stay visible to them; an unknown tab returns to the first one.
  await page.evaluate(() => { location.hash = '#/account/groups'; });
  await expect.poll(() => hash(page)).toBe('#/account');
  await expect(page.getByRole('tab', { name: 'Groups', exact: true })).toHaveCount(0);
  // #1740: Tenants is the operator's too, at its former address and (#2189) at its own.
  for (const target of ['#/identity/tenants', '#/operator/tenants']) {
    await page.evaluate(value => { location.hash = '#/spaces'; location.hash = value; }, target);
    await expect.poll(() => hash(page)).toBe('#/account');
    await expect(page.getByRole('tab', { name: 'Tenants', exact: true })).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Tenants', exact: true })).toHaveCount(0);
  }
  await expect(page.getByRole('link', { name: 'Tenants', exact: true })).toHaveCount(0);
  // #2195: Memory Operations is the operator's too; its address sends a signed-in person who is not one to Account.
  await page.evaluate(() => { location.hash = '#/spaces'; location.hash = '#/operator/memory'; });
  await expect.poll(() => hash(page)).toBe('#/account');
  await expect(page.getByRole('heading', { name: 'Memory Operations', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Memory Operations', exact: true })).toHaveCount(0);
});

test('a delegated group manager keeps their groups under Account, not under a second screen', async ({ page }) => {
  await harness(page, 'light', { session: session(), access: withDelegation() });
  await page.goto(`${ORIGIN}/#/account/groups`);
  await inShell(page);
  await expect(page.getByRole('tab', { name: 'Groups', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('table', { name: 'Groups', exact: true })).toContainText('Research team');
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveCount(0);
});

// #2189: Tenants is its own Platform Ops item at `#/operator/tenants`. The group lists Users & Groups and Tenants
// for an operator; the former tab address opens the new screen in place of its own history entry.
test('#2189 Tenants is its own item; the former Tenants address opens it and browser Back keeps working', async ({ page }) => {
  await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  await serveTenants(page, [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }], []);
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  // #2195: Memory Operations joins the group after Tenants.
  await expect(page.locator('#sidebarNavOperator').getByRole('link')).toHaveText(['Configuration', 'Users & Groups', 'Tenants', 'Memory Operations']);
  await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toHaveAttribute('aria-current', 'page');
  await page.evaluate(() => { location.hash = '#/identity/tenants'; });
  await expect.poll(() => hash(page)).toBe('#/operator/tenants');
  await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'Tenants', exact: true })).toBeVisible();
  await expect(page.getByRole('tab')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Tenants', exact: true })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).not.toHaveAttribute('aria-current', 'page');
  // The redirect replaced the old address: Back returns to the screen the person came from, then Forward to Tenants.
  await page.goBack();
  await expect.poll(() => hash(page)).toBe('#/identity/users');
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.goForward();
  await expect.poll(() => hash(page)).toBe('#/operator/tenants');
  await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
  // A direct load of the former address, and a reload of the new one, land on the same screen.
  await page.goto('about:blank');
  await page.goto(`${ORIGIN}/#/identity/tenants`);
  await inShell(page);
  await expect.poll(() => hash(page)).toBe('#/operator/tenants');
  await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
  await page.reload();
  await inShell(page);
  await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
  // Tenants is not a tab any more: Users & Groups no longer lists it,.
  await page.goto('about:blank');
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  await expect(page.getByRole('tab', { name: 'Tenants', exact: true })).toHaveCount(0);
});

test('direct URL, reload and back/forward work on every sub-route, and a tab change keeps the screen', async ({ page }) => {
  await harness(page, 'light', { session: operator(), access: access(true) });
  await page.goto(`${ORIGIN}/#/identity/providers`);
  await inShell(page);
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.reload();
  await inShell(page);
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveAttribute('aria-selected', 'true');
  // A tab click is a history entry on the same open screen: the container is not rebuilt.
  await page.locator('#identityPage').evaluate(node => { node.dataset.opened = 'yes'; });
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  await expect.poll(() => hash(page)).toBe('#/identity/groups');
  await expect(page.locator('#identityPage')).toHaveAttribute('data-opened', 'yes');
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  await expect.poll(() => hash(page)).toBe('#/identity/users');
  await page.goBack();
  await expect.poll(() => hash(page)).toBe('#/identity/groups');
  await expect(page.getByRole('tab', { name: 'Groups', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.goBack();
  await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.goForward();
  await expect(page.getByRole('tab', { name: 'Groups', exact: true })).toHaveAttribute('aria-selected', 'true');
  // Deployment operations use Identity; Account still has the operator's own agents.
  await page.goto(`${ORIGIN}/#/account/agents`);
  await expect.poll(() => hash(page)).toBe('#/account/agents');
  await expect(page.getByRole('tab', { name: 'Agents', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('button', { name: 'Create agent', exact: true })).toBeVisible();
});

test('the sign-in card only signs in: no identity screen, no return button, no operator setup', async ({ page }) => {
  await harness(page, 'light', { providers: [{ connection_id: '00000000-0000-4000-8000-000000000006', issuer: 'https://accounts.google.com' }] });
  await page.goto(`${ORIGIN}/`);
  const overlay = page.locator('#loginOverlay');
  await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
  await expect(overlay.getByRole('button', { name: 'Return to Home', exact: true })).toHaveCount(0);
  await expect(overlay.getByRole('heading', { name: 'Identity and access' })).toHaveCount(0);
  await expect(overlay.getByRole('heading', { name: 'Users & Groups' })).toHaveCount(0);
  await expect(overlay.getByRole('heading', { name: 'Tenants' })).toHaveCount(0);
  await expect(overlay.getByRole('tab')).toHaveCount(0);
  await expect(overlay.getByText('Signed in', { exact: true })).toHaveCount(0);
  // #3123: people sign in with their own account; the card has no agent-token field.
  await expect(page.getByLabel('Access token')).toHaveCount(0);
  await expect(overlay).not.toContainText(/access token|read-only token|legacy token/i);
  // #3323: where providers are configured and the first operator are not on the card; they have their own page.
  await noOperatorSetup(page);
  await expect(overlay.getByRole('button', { name: 'Set up Google sign-in', exact: true })).toHaveCount(0);
});

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`the sign-in card holds sign-in and nothing for the operator ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    await harness(page, theme, { providers: [GOOGLE] });
    await page.goto(`${ORIGIN}/`);
    const overlay = page.locator('#loginOverlay');
    await expect(page.getByRole('button', { name: 'Continue with Google', exact: true })).toBeVisible();
    await noHorizontalScroll(page);
    await page.screenshot({ path: path.join(EVIDENCE, `sign-in-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    await noOperatorSetup(page);
  });
}

test('a signed-in person never meets the sign-in card: no event or call reopens it', async ({ page }) => {
  const state = await harness(page, 'light', { session: operator(), access: access(true) });
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  await page.evaluate(() => document.dispatchEvent(new CustomEvent('portal:identity-access')));
  await page.goto(`${ORIGIN}/#/spaces/demo/settings`);
  await overlayHidden(page);
  // #2195: an operator manages access, project access included, in Memory Operations.
  await serveMemoryOperations(page, {});
  await page.getByRole('button', { name: 'Open Memory Operations', exact: true }).click();
  await expect.poll(() => hash(page)).toBe('#/operator/memory');
  await inShell(page);
  await expect(page.getByRole('heading', { level: 1, name: 'Memory Operations', exact: true })).toBeVisible();
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  expect(state.portal.calls.filter(call => /_token/.test(call.tool))).toEqual([]);
});

test('a switched account replaces the previous person on the open screen', async ({ page }) => {
  const state = await harness(page, 'light', { session: session(), access: access(false) });
  await page.goto(`${ORIGIN}/#/account`);
  await inShell(page);
  state.session = session({ user_id: '00000000-0000-4000-8000-000000000009', email: 'other@example.org' });
  const visible = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(async () => { await visible(); await expect(page.locator('#identityBlock')).toContainText('other@example.org', { timeout: playwrightTimeout(1000) }); }).toPass();
  await expect(page.locator('#identityPage')).toContainText('other@example.org');
  await expect(page.getByText('owner@example.org')).toHaveCount(0);
  await overlayHidden(page);
});

// #1740: legacy token administration is removed, not migrated. A token session keeps the Portal but has no
// identity screen and no access entry; `#/access` and `#/identity/tokens` are unknown routes for everyone.
test('a token administrator has no identity screen: #/access and #/identity/tokens no longer exist', async ({ page }) => {
  // A token-opened session (no browser session), as before: the shell opens from the legacy probe.
  const portal = await routePortal(page);
  await page.goto(`${ORIGIN}/#/access`);
  await expect.poll(() => hash(page)).toBe('#/dashboard');
  await expect(page.locator('#accessPageView')).toHaveCount(0);
  await expect(page.getByRole('tab', { name: 'Legacy tokens', exact: true })).toHaveCount(0);
  await navLink(page, 'Home');
  await expect(page.getByRole('link', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Access', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Tenants', exact: true })).toHaveCount(0);
  for (const target of ['#/identity', '#/identity/tokens', '#/identity/tenants', '#/operator/tenants', '#/account']) {
    await page.evaluate(value => { location.hash = '#/spaces'; location.hash = value; }, target);
    await expect.poll(() => hash(page)).toBe('#/dashboard');
  }
  // No token administration tool is ever called.
  expect(portal.calls.filter(call => /_token|admin_list_tokens/.test(call.tool))).toEqual([]);
});

test('a signed-in session never reaches token administration: the legacy routes do not exist', async ({ page }) => {
  const state = await harness(page, 'light', { session: operator(), access: access(true) });
  await page.goto(`${ORIGIN}/#/access`);
  await expect.poll(() => hash(page)).toBe('#/dashboard');
  await overlayHidden(page);
  await expect(page.getByRole('tab', { name: 'Legacy tokens', exact: true })).toHaveCount(0);
  await page.evaluate(() => { location.hash = '#/identity/tokens'; });
  await expect.poll(() => hash(page)).toBe('#/dashboard');
  expect(state.portal.calls.filter(call => /_token/.test(call.tool))).toEqual([]);
  expect(state.requests.filter(request => request.includes('/api/login'))).toEqual([]);
});

// #1741: the Account screen on the design system. Store sessions name the personal-space state
// (#1749 decision 3bbb789a); 1.7.0 has no self-service email change (#1727, pilot B.6).
const own = (signIn, extra = {}) => ({ user_id: '00000000-0000-4000-8000-000000000002', display_email: 'owner@example.org', status: 'active', source: 'jit',
  effective_rights: [{ resource_kind: 'space', resource_id: 'demo', actions: ['read'] }], directory_managed: false, sign_in: signIn, ...extra });
const PERSONAL = { binding_id: '00000000-0000-4000-8000-000000000005', space_id: `p_${'a'.repeat(32)}`, user_id: '00000000-0000-4000-8000-000000000002', provisioning_state: 'committed' };
const accountAgent = (agent_id, display_name, associated_principal_id = id(2)) => ({
  agent_id, display_name, associated_principal_id, association_kind: 'user', status: 'active',
});
const accountCredential = (credential_id, principal_id, expires_at_utc, revoked_at_utc = null) => ({
  credential_id, principal_id, expires_at_utc, revoked_at_utc,
});
const accountCredentials = {
  agents: [accountAgent(id(141), 'Current agent'), accountAgent(id(142), 'Expired agent'),
    accountAgent(id(143), 'Revoked agent'), accountAgent(id(144), 'Another user’s agent', id(3))],
  credentials: [accountCredential(id(151), id(141), '2099-01-01T00:00:00Z'),
    { ...accountCredential(id(152), id(141), null), oauth_managed: true },
    accountCredential(id(153), id(142), '2020-01-01T00:00:00Z'),
    accountCredential(id(154), id(143), '2099-01-01T00:00:00Z', '2020-01-01T00:00:00Z'),
    accountCredential(id(155), id(144), '2099-01-01T00:00:00Z')],
};
const localOnly = () => session({ email_authority: 'local', email_verifier: null, connection_id: null });
const signInCases = {
  oidc: { session: () => session(), signIn: { local: null, external: 1 }, methods: 'Identity provider (Google)', local: false },
  local: { session: localOnly, signIn: { local: 'active', external: 0 }, methods: 'Password and authenticator', local: true },
  combined: { session: () => session(), signIn: { local: 'active', external: 1 }, methods: 'Identity provider (Google) · Password and authenticator', local: true },
};

for (const state of ['active', 'retired', 'none']) {
  test(`#1741 a store session shows its personal space as ${state}, through the ordinary space route only`, async ({ page }, info) => {
    const harnessState = await harness(page, 'light', { session: session({ personal_space: state, tenant_name: 'Acme research' }),
      access: { ...access(false), users: [own({ local: null, external: 1 })],
        ...(state === 'active' ? { personal_spaces: [PERSONAL], ...accountCredentials } : {}) } });
    await page.goto(`${ORIGIN}/#/account`);
    await inShell(page);
    await expect(page.getByRole('heading', { name: 'Your personal space', exact: true })).toBeVisible();
    await expect(page.getByText(/Deployment operators retain their documented access/)).toBeVisible();
    await expect(page.locator('#identityPage')).toContainText('Tenant: Acme research.');
    const open = page.getByRole('link', { name: 'Open your personal space', exact: true });
    if (state === 'active') {
      await expect(open).toHaveAttribute('href', `#/spaces/${PERSONAL.space_id}`);
      await expect(page.getByText('Active', { exact: true })).toBeVisible();
    } else await expect(open).toHaveCount(0);
    if (state === 'retired') await expect(page.getByText('Retired by an operator', { exact: true })).toBeVisible();
    else await expect(page.getByText('Retired by an operator', { exact: true })).toHaveCount(0);
    if (state === 'none') await expect(page.getByText('Not available yet', { exact: true })).toBeVisible();
    // The dedicated personal routes answer 503 in store mode and are deleted by #1731: never offered, never called.
    for (const name of ['Open or initialize personal space', 'Read personal Short', 'Read personal Mid'])
      await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
    // Rights and issued credentials are separate DS sections; neither reports a verified client connection.
    await expect(page.getByRole('table', { name: 'Granted rights', exact: true }).getByRole('cell', { name: 'space: demo', exact: true })).toBeVisible();
    const credentials = page.getByRole('region', { name: 'Active agent credentials', exact: true });
    if (state === 'active') {
      await expect(credentials.getByRole('cell', { name: 'Current agent', exact: true })).toHaveCount(2);
      await expect(credentials.getByRole('cell', { name: 'API token …00000151', exact: true })).toBeVisible();
      await expect(credentials.getByRole('cell', { name: 'OAuth credential …00000152', exact: true })).toBeVisible();
      await expect(credentials.getByRole('cell', { name: 'No expiry', exact: true })).toBeVisible();
      await expect(credentials.getByRole('row')).toHaveCount(3);
      await expect(credentials.getByRole('columnheader', { name: 'Connection', exact: true })).toHaveCount(0);
    } else {
      await expect(credentials.getByRole('heading', { name: 'No active agent credentials', exact: true })).toBeVisible();
      await expect(credentials.getByRole('table')).toHaveCount(0);
    }
    expect(harnessState.requests.filter(request => request.includes('/personal-space'))).toEqual([]);
    if (state === 'active') {
      const personal = { space_id: PERSONAL.space_id, kind: 'personal', display_name: 'Personal space', owner: 'Camille Durand',
        created_by: { source: 'recorded', kind: 'system', id: null, name: 'System' },
        description: 'Personal memory', live_notes_count: 0, bank_files_count: 7, session_actions: ['read', 'write', 'manage'] };
      harnessState.portal.spaces.push(personal, { space_id: 'p_common', session_actions: ['read'],
        created_by: { source: 'legacy_owner', kind: null, id: null, name: 'Project team' } });
      await page.route(`${ORIGIN}/api/tool`, async route => {
        const { tool, arguments: args } = route.request().postDataJSON();
        if (args.space_id !== personal.space_id) return route.fallback();
        if (tool === 'space_info') return route.fulfill({ json: { status: 'ok', ...personal, hive_status_label: 'local_only',
          created_at: '2026-11-08T10:00:00Z', live: { notes_count: 0 }, bank: { files_count: 7 } } });
        if (tool === 'graph_status') return route.fulfill({ json: { status: 'ok', space_id: personal.space_id, connected: false } });
        return route.fallback();
      });
      await page.setViewportSize(views[0]);
      await page.goto(`${ORIGIN}/#/spaces`);
      const row = page.getByRole('row', { name: 'Open Personal space', exact: true });
      await expect(row.getByRole('cell', { name: 'Personal space', exact: true })).toBeVisible();
      await expect(page.getByRole('columnheader', { name: 'Owner', exact: true })).toHaveCount(0);
      await expect(row.locator('[data-created-by="recorded"]')).toHaveText('System');
      await expect(row.getByRole('cell', { name: personal.owner, exact: true })).toHaveCount(0);
      await expect(page.getByRole('row', { name: 'Open p_common', exact: true }).locator('[data-created-by="legacy_owner"]'))
        .toHaveText('Project teamFrom legacy Owner field');
      await page.screenshot({ path: info.outputPath('personal-space-list.png'), animations: 'disabled' });
      await page.getByRole('searchbox', { name: 'Search spaces' }).fill('Personal space');
      await expect(page.locator('#spacesPage [data-space-row]')).toHaveCount(1);
      await row.press('Enter');
      await expect(page).toHaveURL(`${ORIGIN}/#/spaces/${personal.space_id}`);
      await expect(page.getByRole('heading', { name: 'Personal space', exact: true })).toBeVisible();
      await expect(page.locator('#portalTopbarCrumbs')).toContainText('Personal space');
      await expect(page.locator('.hm-space-base-owner').filter({ hasText: personal.owner })).toHaveText(personal.owner);
      await page.evaluate(() => {
        Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.copiedSpaceId = value; } } });
      });
      await page.getByRole('button', { name: `Copy ${personal.space_id}`, exact: true }).click();
      await expect(page.getByRole('button', { name: 'Copied', exact: true })).toBeVisible();
      expect(await page.evaluate(() => window.copiedSpaceId)).toBe(personal.space_id);
      // #2122: the Access section of the owner's personal space explains its privacy, with no control.
      await page.getByRole('tab', { name: 'Access', exact: true }).click();
      await expect(page).toHaveURL(`${ORIGIN}/#/spaces/${personal.space_id}/access`);
      await expect(page.locator('[data-space-access="personal"]').getByRole('heading', { level: 2 })).toHaveText('This personal space is private');
      await expect(page.getByRole('tabpanel').getByRole('button')).toHaveCount(0);
      await page.setViewportSize(views[2]);
      await expect(page.locator('[data-space-access="personal"]')).toBeVisible();
      await expect(page.locator('.hm-space-base-owner').filter({ hasText: personal.owner })).toHaveText(personal.owner);
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await page.screenshot({ path: info.outputPath('personal-space-detail-mobile.png'), animations: 'disabled' });
      // #3325: who created the space is read in Settings, "About this space", once, never in the header.
      const createdBy = page.getByRole('region', { name: 'About this space', exact: true }).locator('[data-created-by="recorded"]');
      for (const view of [views[2], views[0]]) {
        await page.setViewportSize(view);
        await page.getByRole('tab', { name: 'Settings', exact: true }).click();
        await expect(page).toHaveURL(`${ORIGIN}/#/spaces/${personal.space_id}/settings`);
        await expect(createdBy).toHaveText('System');
        await expect(page.locator('[data-created-by]')).toHaveCount(1);
        await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      }
    }
  });
}

for (const [name, item] of Object.entries(signInCases)) {
  test(`#1741 Security groups the ${name} sign-in and offers no self-service email change`, async ({ page }) => {
    const state = await harness(page, 'light', { session: item.session(), access: { ...access(false), users: [own(item.signIn)] } });
    await page.goto(`${ORIGIN}/#/account/security`);
    await inShell(page);
    await expect(page.getByRole('tab', { name: 'Security', exact: true })).toHaveAttribute('aria-selected', 'true');
    for (const heading of ['Sign-in', 'Sessions']) await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Password and authenticator', exact: true })).toHaveCount(item.local ? 1 : 0);
    const facts = page.locator('.hm-account-facts');
    await expect(facts.locator('div').filter({ hasText: 'Sign-in methods' }).locator('dd')).toHaveText(item.methods);
    await expect(page.getByText(item.session().email_authority === 'local'
      ? 'This email identifies your local sign-in. A deployment operator can change it.'
      : /updates this email from the verified address Google reports/)).toBeVisible();
    await expect(page.getByText('Change email', { exact: true })).toHaveCount(0);
    await expect(page.getByRole('textbox', { name: 'New verified email' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Sign out of all sessions', exact: true })).toBeEnabled();
    expect(state.requests.filter(request => request.includes('email-change'))).toEqual([]);
  });
}

test('#1741 a pending email from the legacy session read raises no self-service banner', async ({ page }) => {
  await harness(page, 'light', { session: session({ email_change_status: 'pending' }), access: access(true) });
  await page.goto(`${ORIGIN}/#/account`);
  await inShell(page);
  await expect(page.getByText(/Use Change email/)).toHaveCount(0);
  await expect(page.getByText(/differs from your account email/)).toHaveCount(0);
});

// ── #1740: Users & Groups on the design system ──────────────────────────────────────────────
// Realistic synthetic identities: several people with mixed sign-in methods, a standalone and a linked
// agent, credentials, groups with memberships, projects with bindings and multiple grants, providers.
const rights = (...pairs) => pairs.map(([resource_id, actions, resource_kind = 'space']) => ({ resource_kind, resource_id, actions }));
const populated = () => ({ ...access(true),
  users: [
    { user_id: id(2), display_email: 'owner@example.org', status: 'active', deployment_grant_id: id(40), sign_in: { local: null, external: 1 }, effective_rights: rights(['team-research', ['manage', 'read', 'write']], ['ops-runbooks', ['read']]) },
    { user_id: id(31), display_email: 'amelie.durand@lesur.example', status: 'active', sign_in: { local: 'active', external: 1 }, effective_rights: rights(['team-research', ['read', 'write']]) },
    { user_id: id(32), display_email: 'kenji.sato@lesur.example', status: 'active', sign_in: { local: 'setup', external: 0 }, effective_rights: [] },
    { user_id: id(33), display_email: 'former.contractor@partner.example', status: 'suspended', sign_in: { local: 'disabled', external: 0 }, effective_rights: [] },
  ],
  agents: [
    { agent_id: id(41), display_name: 'Research assistant', status: 'active', association_kind: 'user', associated_principal_id: id(31), association_revision: 2,
      creator: { kind: 'user', user_id: id(2) }, effective_rights: rights(['team-research', ['read', 'write']]) },
    { agent_id: id(42), display_name: 'Nightly consolidation runner', status: 'active', association_kind: 'none', associated_principal_id: null, association_revision: 0,
      creator: { kind: 'user', user_id: id(2) }, effective_rights: rights(['ops-runbooks', ['read']]) },
  ],
  credentials: [
    { credential_id: id(51), principal_id: id(41), expires_at_utc: '2099-01-01T00:00:00Z', revoked_at_utc: null, effective_rights: [{ space_id: 'team-research', actions: ['read', 'write'] }] },
    { credential_id: id(52), principal_id: id(42), expires_at_utc: '2026-10-01T00:00:00Z', revoked_at_utc: '2026-09-20T00:00:00Z', effective_rights: [] },
  ],
  groups: [{ group_id: id(61), display_name: 'Research team', status: 'active', source: 'local', can_manage_members: true, effective_rights: rights(['team-research', ['read', 'write']]) },
    { group_id: id(62), display_name: 'Operations on-call', status: 'active', source: 'local', can_manage_members: true, effective_rights: rights(['ops-runbooks', ['read']]) }],
  memberships: [{ membership_id: id(71), group_id: id(61), member_kind: 'user', member_id: id(31), status: 'active', source: 'local', effective_rights: rights(['team-research', ['read', 'write']]) },
    { membership_id: id(72), group_id: id(62), member_kind: 'user', member_id: id(32), status: 'active', source: 'local', effective_rights: rights(['ops-runbooks', ['read']]) }],
  projects: [{ project_id: id(81), display_name: 'Market research 2027', status: 'active', actions: ['manage', 'read', 'write'] }, { project_id: id(82), display_name: 'Operations', status: 'active', actions: ['read'] }],
  space_projects: [{ binding_id: id(91), space_id: 'team-research', project_id: id(81), status: 'active' }],
  grants: [{ grant_id: id(101), recipient_kind: 'group', recipient_id: id(61), resource_kind: 'space', resource_id: 'team-research', actions: ['read', 'write'], status: 'active' },
    { grant_id: id(102), recipient_kind: 'agent', recipient_id: id(42), resource_kind: 'space', resource_id: 'ops-runbooks', actions: ['read'], status: 'active' },
    { grant_id: id(103), recipient_kind: 'user', recipient_id: id(31), resource_kind: 'project', resource_id: id(81), actions: ['manage', 'read', 'write'], status: 'active' }],
  spaces: [{ space_id: 'team-research', actions: ['manage', 'read', 'write'] }, { space_id: 'ops-runbooks', actions: ['manage', 'read', 'write'] }],
  providers: [{ oidc_connection_id: id(6), display_name: 'Google Workspace', issuer: 'https://accounts.google.com', status: 'active', client_id: 'portal-client' },
    { oidc_connection_id: id(111), display_name: 'Partner Keycloak', issuer: 'https://id.partner.example/realms/hivemind', status: 'disabled', client_id: 'hivemind' }],
  delegated_reductions_available: true });
// A store-mode operator session names its selected tenant.
const tenantOperator = () => session({ operator_scope: 'deployment_operator', operator_available: true, tenant_id: id(201), tenant_name: 'Lesur research' });
const TENANT_TABS = [['users', 'Users'], ['agents', 'Agents and credentials'], ['groups', 'Groups'], ['providers', 'Identity providers']];
// #2189: every operator screen of the access group. Tenants left the tabs: it is its own screen, without any. #2195: so
// did Projects and rights: projects (with their spaces) are listed by Memory Operations, without tabs either.
const OPERATOR_SCREENS = [...TENANT_TABS.map(([tab, label]) => [tab, label, `#/identity/${tab}`, 'Users & Groups']),
  ['tenants', null, '#/operator/tenants', 'Tenants'], ['memory', null, '#/operator/memory', 'Memory Operations']];
const EMPTY_TITLES = { users: 'No users', groups: 'No groups', memory: 'No spaces', providers: 'No identity providers', agents: 'No agents', tenants: 'No tenants' };

// The store's tenant administration (#1727), faithful to its body contract: exactly {operation, tenant_id, name};
// the read also names the selected tenant and its members (#1768).
async function serveTenants(page, tenants, posts, answer = () => null, members = []) {
  await page.route(`${ORIGIN}/api/auth17/browser/tenants`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants, tenant_id: id(201), members } });
    const body = route.request().postDataJSON(); posts.push(body);
    const refusal = answer(body);
    if (refusal) return route.fulfill(refusal);
    if (body.operation === 'create') tenants.push({ tenant_id: body.tenant_id, name: body.name, status: 'active' });
    if (body.operation === 'rename') tenants.find(t => t.tenant_id === body.tenant_id).name = body.name;
    if (body.operation === 'suspend') tenants.find(t => t.tenant_id === body.tenant_id).status = 'suspended';
    return route.fulfill({ json: { status: 'ok' } });
  });
}

// #2191: the tenant switcher is the sidebar's tenant menu, under the person's name; a menu item switches at once.
// A tenant opens in a drawer (named by the tenant) from its row; the page under it leaves the accessibility tree.
const tenantMenu = page => page.locator('#identityBlock').getByRole('group', { name: 'Tenant', exact: true });
async function switchTo(page, name) {
  await tenantMenu(page).getByRole('button', { name: /switch tenant$/ }).click();
  await page.getByRole('menuitem', { name, exact: true }).click();
}
async function openTenant(page, name) {
  await page.getByRole('table', { name: 'Tenants', exact: true }).getByRole('row', { name: `${name}, open tenant`, exact: true }).click();
  const drawer = page.getByRole('dialog', { name, exact: true });
  await expect(drawer).toBeVisible();
  return drawer;
}
const footerButtons = drawer => drawer.locator('[data-slot="drawer-footer"] button');

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`#1740 every Users & Groups tab and the Tenants screen populated and empty ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    const state = await harness(page, theme, { session: tenantOperator(), access: populated() });
    const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }, { tenant_id: id(202), name: 'Partner pilot', status: 'active' },
      { tenant_id: id(203), name: 'Archived 2025 trial', status: 'suspended' }];
    const members = [{ user_id: id(2), role: 'manager' }, { user_id: id(31), role: 'member' }, { user_id: id(32), role: 'member' }];
    await serveTenants(page, tenants, [], () => null, members);
    const memory = await serveMemoryOperations(page, {});
    for (const [variant, data] of [['populated', null], ['empty', access(true)]]) {
      if (data) {
        state.access = data; tenants.length = 0; members.length = 0;
        memory.data = { tenant_id: id(201), projects: [], spaces: [], operations: { status: 'ok', as_of: new Date().toISOString() } };
      }
      for (const [tab, label, address, screen] of OPERATOR_SCREENS) {
        await page.goto(`${ORIGIN}/${address}`);
        await inShell(page);
        if (label) await expect(page.getByRole('tab', { name: label, exact: true })).toHaveAttribute('aria-selected', 'true');
        else await expect(page.getByRole('tab')).toHaveCount(0);
        await expect(page.getByRole('heading', { level: 1, name: screen, exact: true })).toBeVisible();
        if (variant === 'empty') await expect(page.getByRole('heading', { name: EMPTY_TITLES[tab], exact: true })).toBeVisible();
        else await expect(page.locator('#identityPage table').first()).toBeVisible();
        await settle(page);
        await noHorizontalScroll(page);
        expect(await smallTouchTargets(page, '#identityPage :is(button, [role="tab"])')).toEqual([]);
        await page.screenshot({ path: path.join(EVIDENCE, `ds-${tab}-${variant}-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
      }
    }
    expect(state.portal.unexpected).toEqual([]);
  });
}

test('#1740 Tenants: list, create, rename and confirmed suspend on the store contract; membership read-only', async ({ page }) => {
  const state = await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }, { tenant_id: id(202), name: 'Partner pilot', status: 'active' }];
  const posts = [];
  // #2191: the operator's memberships; creation makes them a manager of the new tenant.
  const memberships = [{ tenant_id: id(201), name: 'Lesur research' }, { tenant_id: id(202), name: 'Partner pilot' }];
  await serveTenants(page, tenants, posts, body => { if (body.operation === 'create') memberships.push({ tenant_id: body.tenant_id, name: body.name }); return null; });
  const switches = [];
  await serveSelection(page, memberships, switches);
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  // The shell names the session's tenant.
  await expect(tenantMenu(page)).toContainText('Lesur research');
  const table = page.getByRole('table', { name: 'Tenants', exact: true });
  await expect(table.getByRole('row', { name: /Lesur research/ })).toContainText('Current');
  // #2191: no row menu any more; a tenant opens in its drawer, whose footer holds its actions.
  await expect(table.getByRole('button')).toHaveCount(0);
  // The session's own tenant offers no suspension.
  let drawer = await openTenant(page, 'Lesur research');
  await expect(footerButtons(drawer)).toHaveText(['Close', 'Rename tenant…']);
  await drawer.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(drawer).toHaveCount(0);
  // Create: a client UUID and exactly the three documented fields.
  await page.getByRole('button', { name: 'Create tenant', exact: true }).click();
  const create = page.getByRole('dialog', { name: 'Create tenant', exact: true });
  await create.getByRole('textbox', { name: 'Tenant name', exact: true }).fill('Field operations');
  await create.getByRole('button', { name: 'Create tenant', exact: true }).click();
  await expect(create).toHaveCount(0);
  expect(Object.keys(posts[0]).sort()).toEqual(['name', 'operation', 'tenant_id']);
  expect(posts[0]).toMatchObject({ operation: 'create', name: 'Field operations' });
  expect(posts[0].tenant_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  await expect(table).toContainText('Field operations');
  // Rename keeps the tenant ID.
  drawer = await openTenant(page, 'Partner pilot');
  // The safe action first, the danger action last (DESIGN_SYSTEM Dialog and Drawer).
  await expect(footerButtons(drawer)).toHaveText(['Close', 'Rename tenant…', 'Suspend tenant…']);
  // D4: another tenant's members are neither read nor shown; its drawer offers to switch to it instead.
  await expect(drawer.getByRole('table', { name: 'Tenant members', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Switch to Partner pilot', exact: true })).toBeVisible();
  await drawer.getByRole('button', { name: 'Rename tenant…', exact: true }).click();
  const rename = page.getByRole('dialog', { name: 'Rename tenant', exact: true });
  await rename.getByRole('textbox', { name: 'New name', exact: true }).fill('Partner programme');
  await rename.getByRole('button', { name: 'Rename tenant', exact: true }).click();
  await expect(rename).toHaveCount(0);
  expect(posts[1]).toEqual({ operation: 'rename', tenant_id: id(202), name: 'Partner programme' });
  // The drawer stays open on the renamed tenant.
  drawer = page.getByRole('dialog', { name: 'Partner programme', exact: true });
  await expect(drawer).toBeVisible();
  // Suspension is confirmed first and sends a null name.
  await drawer.getByRole('button', { name: 'Suspend tenant…', exact: true }).click();
  const suspend = page.getByRole('dialog', { name: 'Suspend tenant', exact: true });
  await expect(suspend.getByRole('button', { name: 'Suspend tenant', exact: true })).toBeDisabled();
  expect(posts).toHaveLength(2);
  await suspend.getByRole('checkbox').check();
  await suspend.getByRole('button', { name: 'Suspend tenant', exact: true }).click();
  await expect(suspend).toHaveCount(0);
  expect(posts[2]).toEqual({ operation: 'suspend', tenant_id: id(202), name: null });
  // A suspended tenant offers no action, and focus leaves the removed Suspend button for the drawer's Close.
  await expect(footerButtons(drawer)).toHaveText(['Close']);
  await expect(drawer.getByRole('button', { name: 'Close', exact: true })).toBeFocused();
  await expect(drawer).toContainText('Suspended');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await expect(table.getByRole('row', { name: /Partner programme/ })).toContainText('Suspended');
  // A suspended tenant offers no switch; a tenant the operator belongs to is switched to from its drawer, which reloads
  // the page on the new session through the same switch as the menu.
  await expect((await openTenant(page, 'Partner programme')).getByRole('button', { name: /^Switch to / })).toHaveCount(0);
  await page.keyboard.press('Escape');
  drawer = await openTenant(page, 'Field operations');
  state.session = session({ operator_scope: 'deployment_operator', operator_available: true, tenant_id: posts[0].tenant_id, tenant_name: 'Field operations' });
  const reloaded = page.waitForEvent('framenavigated');
  await drawer.getByRole('button', { name: 'Switch to Field operations', exact: true }).click();
  await reloaded;
  expect(switches).toEqual([{ tenant_id: posts[0].tenant_id }]);
  await inShell(page);
  await expect(tenantMenu(page).getByRole('button', { name: 'Tenant Field operations, switch tenant', exact: true })).toBeVisible();
});

// #1768 membership actions are access actions, sent with a client-generated retry identity (#1731).
test('#1740 Tenants: members of the selected tenant are listed, added, re-roled and removed with a reason', async ({ page }) => {
  // R1-F3: like the real store's tenant-scoped inventory, Users lists only this tenant's active members, so a
  // newcomer (id 32, member of another tenant) is never offered by a picker and is added by user ID.
  const users = [{ user_id: id(2), display_email: 'owner@example.org', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(31), display_email: 'amelie.durand@lesur.example', status: 'active', sign_in: {}, effective_rights: [] }];
  await harness(page, 'light', { session: tenantOperator(), access: { ...access(true), users } });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }];
  const members = [{ user_id: id(2), role: 'manager' }, { user_id: id(31), role: 'member' }];
  await serveTenants(page, tenants, [], () => null, members);
  const actions = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON(); actions.push(body);
    const request = body.request;
    if (request.tag === 'tenant_member_add') {
      const row = members.find(m => m.user_id === request.user_id);
      if (row) row.role = request.role; else members.push({ user_id: request.user_id, role: request.role });
    }
    if (request.tag === 'tenant_member_remove') members.splice(members.findIndex(m => m.user_id === request.user_id), 1);
    return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
  });
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  // #2191: the selected tenant's members are in its drawer, each with an avatar beside the name.
  const drawer = await openTenant(page, 'Lesur research');
  const table = drawer.getByRole('table', { name: 'Tenant members', exact: true });
  await expect(drawer.getByRole('heading', { name: 'Members', exact: true })).toBeVisible();
  await expect(table.locator('[data-slot="avatar"]')).toHaveCount(2);
  await expect(table.getByRole('row', { name: /owner@example.org/ })).toContainText('Manager');
  await expect(table.getByRole('row', { name: /amelie.durand/ })).toContainText('Member');
  // Add: a person who is not a member yet, by user ID, a role and a reason. Malformed or existing IDs stay in the form.
  await drawer.getByRole('button', { name: 'Add member', exact: true }).click();
  const add = page.getByRole('dialog', { name: 'Add member', exact: true });
  const userId = add.getByRole('textbox', { name: 'User ID', exact: true });
  await add.getByRole('textbox', { name: 'Reason (recorded in the audit)', exact: true }).fill('Leads the 2027 study');
  await userId.fill('kenji.sato@lesur.example');
  await add.getByRole('button', { name: 'Add member', exact: true }).click();
  await expect(add.getByRole('alert')).toContainText("Enter the person's user ID");
  await userId.fill(id(31));
  await add.getByRole('button', { name: 'Add member', exact: true }).click();
  await expect(add.getByRole('alert')).toContainText('already a member');
  expect(actions).toEqual([]);
  await userId.fill(` ${id(32).toUpperCase()} `);
  await add.getByRole('combobox', { name: 'Role', exact: true }).click();
  await page.getByRole('option', { name: 'Manager', exact: true }).click();
  await add.getByRole('button', { name: 'Add member', exact: true }).click();
  await expect(add).toHaveCount(0);
  expect(actions[0]).toMatchObject({ route: 'reductions', request: { tag: 'tenant_member_add', user_id: id(32), role: 'manager', reason: 'Leads the 2027 study' } });
  expect(Object.keys(actions[0].request).sort()).toEqual(['reason', 'role', 'tag', 'user_id']);
  // The newcomer is not in this tenant's inventory yet: the row names them by ID until the access view lists them.
  await expect(table.getByRole('row', { name: new RegExp(id(32)) })).toContainText('Manager');
  // Role change is an add with the other role.
  await table.getByRole('button', { name: 'Actions for amelie.durand@lesur.example', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Make manager…', exact: true }).click();
  const role = page.getByRole('dialog', { name: 'Change role', exact: true });
  await role.getByRole('textbox', { name: 'Reason (recorded in the audit)', exact: true }).fill('Second reviewer');
  await role.getByRole('button', { name: 'Make manager', exact: true }).click();
  await expect(role).toHaveCount(0);
  expect(actions[1].request).toEqual({ tag: 'tenant_member_add', user_id: id(31), role: 'manager', reason: 'Second reviewer' });
  // Removal states its consequences and needs the acknowledgement before anything is sent.
  await table.getByRole('button', { name: 'Actions for amelie.durand@lesur.example', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Remove from tenant…', exact: true }).click();
  const remove = page.getByRole('dialog', { name: 'Remove from tenant', exact: true });
  await expect(remove).toContainText('the agents they own there are suspended');
  await remove.getByRole('textbox', { name: 'Reason (recorded in the audit)', exact: true }).fill('Left the project');
  await remove.getByRole('button', { name: 'Remove from tenant', exact: true }).click();
  await expect(remove.getByRole('alert')).toContainText('Confirm that this person loses access');
  expect(actions).toHaveLength(2);
  await remove.getByRole('checkbox').check();
  await remove.getByRole('button', { name: 'Remove from tenant', exact: true }).click();
  await expect(remove).toHaveCount(0);
  expect(actions[2].request).toEqual({ tag: 'tenant_member_remove', user_id: id(31), reason: 'Left the project' });
  expect(Object.keys(actions[2].request).sort()).toEqual(['reason', 'tag', 'user_id']);
  await expect(table.getByRole('row', { name: /amelie.durand/ })).toHaveCount(0);
  // The removed row took the focused Actions button with it: focus moves on purpose to the members heading.
  await expect(drawer.getByRole('heading', { name: 'Members', exact: true })).toBeFocused();
});

test('#1740 Tenants: a refusal stays in its dialog and changes nothing; an unavailable store says so', async ({ page }) => {
  const state = await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }, { tenant_id: id(202), name: 'Partner pilot', status: 'active' }];
  const posts = [];
  await serveTenants(page, tenants, posts, () => ({ status: 403, json: { error: 'control_authority' } }));
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  const table = page.getByRole('table', { name: 'Tenants', exact: true });
  const drawer = await openTenant(page, 'Partner pilot');
  await drawer.getByRole('button', { name: 'Rename tenant…', exact: true }).click();
  const rename = page.getByRole('dialog', { name: 'Rename tenant', exact: true });
  await rename.getByRole('textbox', { name: 'New name', exact: true }).fill('Renamed');
  await rename.getByRole('button', { name: 'Rename tenant', exact: true }).click();
  await expect(rename.getByRole('alert')).toContainText('does not authorize');
  await expect(rename.getByRole('textbox', { name: 'New name', exact: true })).toHaveValue('Renamed');
  expect(posts).toHaveLength(1);
  await rename.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(rename).toHaveCount(0);
  // The refusal changed nothing: the drawer still names the tenant, and a new opening starts from its name.
  await expect(drawer).toBeVisible();
  await drawer.getByRole('button', { name: 'Rename tenant…', exact: true }).click();
  await expect(rename.getByRole('textbox', { name: 'New name', exact: true })).toHaveValue('Partner pilot');
  await expect(rename.getByRole('alert')).toHaveCount(0);
  await rename.getByRole('button', { name: 'Cancel', exact: true }).click();
  await drawer.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(table).toContainText('Partner pilot');
  // A deployment without the authority store: the tab says so and offers no action.
  await page.unroute(`${ORIGIN}/api/auth17/browser/tenants`);
  await page.route(`${ORIGIN}/api/auth17/browser/tenants`, route => route.fulfill({ status: 503, json: { error: 'auth_runtime_adapter' } }));
  await page.reload();
  await inShell(page);
  await expect(page.getByText('Tenants are unavailable', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Create tenant', exact: true })).toHaveCount(0);
  expect(state.portal.unexpected).toEqual([]);
});

// #2191: the tenant drawer, its dialogs and the sidebar's tenant menu, measured as the design gate asks (dashboard-reference
// step 3.1): every closing path the screen offers, with reduced motion off and on. The DS Drawer and Dialog move only while
// they stay mounted and their `open` prop changes (one mounted already open jumps in; one unmounted on close vanishes), so
// this records from the page, for every drawer or dialog popup, whether it is added with the DS starting style, and whether
// it is still attached, with its title and content, while it carries the ending style; that is asserted. A frame sampler
// (bounding box, opacity and transform on every animation frame for 700 ms from the action) records each opening and closing
// for the gate evidence. Every action is performed from the keyboard, and where focus lands once the screen has settled is
// asserted (step 3.2). Reduced motion: the structure is the same, and the DS Drawer keeps its opacity fade (the Portal-wide
// rule that removed it is gone since #2265); the DS Dialog has no reduced-motion transition, as in its Storybook story.
async function watchOverlays(page) {
  await page.evaluate(() => {
    const slots = { 'drawer-popup': 'drawer', 'dialog-popup': 'dialog', 'alert-dialog-popup': 'alert' };
    window.__overlays = { mounts: [], endings: [] };
    const seen = new WeakSet();
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node.nodeType !== 1) continue;
          for (const popup of [...(node.matches('[data-slot$="-popup"]') ? [node] : []), ...node.querySelectorAll('[data-slot="drawer-popup"], [data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]')]) {
            if (!slots[popup.dataset.slot] || seen.has(popup)) continue;
            seen.add(popup);
            window.__overlays.mounts.push({ slot: slots[popup.dataset.slot], starting: popup.hasAttribute('data-starting-style') });
          }
        }
        const target = record.target;
        if (record.type === 'attributes' && target.hasAttribute('data-ending-style') && slots[target.dataset?.slot]) {
          window.__overlays.endings.push({ slot: slots[target.dataset.slot], attached: target.isConnected,
            title: target.querySelector('[data-slot$="-header"] h2')?.textContent ?? '',
            content: !!target.querySelector('.hm-account-agent-drawer, form, [data-slot="checkbox"], [data-slot="alert-dialog-header"] p') });
        }
      }
    }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-ending-style'] });
  });
}
// The last popup matching `selector`, on every frame for 700 ms from `act`.
async function sample(page, selector, act) {
  const frames = page.evaluate(selector => new Promise(resolve => {
    const frames = []; const start = performance.now();
    const step = () => {
      const t = Math.round(performance.now() - start);
      const el = [...document.querySelectorAll(selector)].at(-1);
      if (el) {
        const box = el.getBoundingClientRect(); const style = getComputedStyle(el);
        frames.push({ t, connected: el.isConnected, title: el.querySelector('[data-slot$="-header"] h2')?.textContent ?? el.textContent.trim().slice(0, 40),
          key: `${Math.round(box.x)}|${Math.round(box.y)}|${Math.round(box.width)}|${Number(style.opacity).toFixed(2)}|${style.transform}` });
      } else frames.push({ t, connected: false });
      if (t < 700) requestAnimationFrame(step); else resolve(frames);
    };
    requestAnimationFrame(step);
  }), selector);
  await act();
  return frames;
}
const summarize = (frames, phase) => {
  const present = frames.filter(frame => frame.connected);
  const states = new Set(present.map(frame => frame.key)).size;
  return phase === 'open' ? { states, first: present[0]?.key ?? null, final: present.at(-1)?.key ?? null }
    : { states, inDocumentMs: present.at(-1)?.t ?? 0, contentKept: present.every(frame => !!frame.title) };
};
const describeFocus = page => page.evaluate(() => {
  const el = document.activeElement;
  if (!el || el === document.body) return 'body';
  const inDrawer = !!el.closest('[data-slot="drawer-popup"]');
  const name = el.getAttribute('aria-label') || el.textContent.trim().slice(0, 60);
  return `${inDrawer ? 'drawer' : 'page'}: ${el.tagName.toLowerCase()} "${name}"`;
});

for (const reducedMotion of ['no-preference', 'reduce']) test(`#2191 the tenant drawer, its dialogs and the tenant menu keep the DS transitions on every closing path (${reducedMotion})`, async ({ page }) => {
  test.setTimeout(playwrightTimeout(240_000));
  await page.emulateMedia({ reducedMotion });
  await page.setViewportSize(views[0]);
  const users = [{ user_id: id(2), display_email: 'owner@example.org', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(31), display_email: 'amelie.durand@lesur.example', status: 'active', sign_in: {}, effective_rights: [] }];
  await harness(page, 'light', { session: tenantOperator(), access: { ...access(true), users } });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }, { tenant_id: id(202), name: 'Partner pilot', status: 'active' }];
  const members = [{ user_id: id(2), role: 'manager' }, { user_id: id(31), role: 'member' }];
  await serveTenants(page, tenants, [], () => null, members);
  await serveSelection(page, choices, []);
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON(); const request = body.request;
    const row = members.find(item => item.user_id === request.user_id);
    if (request.tag === 'tenant_member_add') { if (row) row.role = request.role; else members.push({ user_id: request.user_id, role: request.role }); }
    if (request.tag === 'tenant_member_remove') members.splice(members.indexOf(row), 1);
    return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
  });
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  await watchOverlays(page);
  const DRAWER = '[data-slot="drawer-popup"]';
  const DIALOG = '[data-slot="dialog-popup"]';
  const press = async (locator, key = 'Enter') => { await locator.focus(); await page.keyboard.press(key); };
  const measured = [];
  const focusLandings = [];
  const expected = { mounts: [], endings: [] };
  // One opening and one closing of an overlay, by one closing path; `title` is what its ending must still show.
  const cycle = async (overlay, slot, path, title, open, close) => {
    const opening = summarize(await sample(page, slot === 'drawer' ? DRAWER : DIALOG, open), 'open');
    await page.waitForTimeout(80);
    const closing = summarize(await sample(page, slot === 'drawer' ? DRAWER : DIALOG, close), 'close');
    await expect(page.locator(slot === 'drawer' ? DRAWER : DIALOG)).toHaveCount(slot === 'drawer' ? 0 : 0);
    measured.push({ overlay, path, open: opening, close: closing });
    expected.mounts.push({ slot, starting: true });
    expected.endings.push([slot, true, title, true]);
  };
  const table = page.getByRole('table', { name: 'Tenants', exact: true });
  const row = name => table.getByRole('row', { name: `${name}, open tenant`, exact: true });
  const drawerOf = name => page.getByRole('dialog', { name, exact: true });
  // The drawer, by each of its closing paths; focus returns to the row that opened it.
  const drawerPaths = [['Escape', () => page.keyboard.press('Escape')],
    ['close button', () => press(drawerOf('Partner pilot').getByRole('button', { name: 'Close tenant drawer', exact: true }))],
    ['footer Close', () => press(drawerOf('Partner pilot').getByRole('button', { name: 'Close', exact: true }))],
    ['backdrop', () => page.mouse.click(300, 450)]];
  for (const [path, close] of drawerPaths) {
    await cycle('Tenant drawer', 'drawer', path, 'Partner pilot', async () => {
      await press(row('Partner pilot'));
      await expect(drawerOf('Partner pilot')).toBeVisible();
      const seconds = await page.locator(DRAWER).evaluate(node => getComputedStyle(node).transitionDuration.split(',').map(parseFloat));
      expect(Math.max(...seconds)).toBeGreaterThan(0);
    }, close);
    if (path !== 'backdrop') {
      await expect(row('Partner pilot')).toBeFocused();
      focusLandings.push({ action: `Close the tenant drawer (${path})`, focus: await describeFocus(page) });
    }
  }
  // Each dialog over the drawer, by Cancel, Escape, its close button, its backdrop and the completion of its action.
  const dialogPaths = (name, submit) => [['Cancel', () => press(page.getByRole('dialog', { name, exact: true }).getByRole('button', { name: 'Cancel', exact: true }))],
    ['Escape', () => page.keyboard.press('Escape')],
    ['close button', () => press(page.getByRole('dialog', { name, exact: true }).getByRole('button', { name: 'Close', exact: true }))],
    ['backdrop', () => page.mouse.click(5, 5)], ['completion', submit]];
  const dialogCycles = async (name, trigger, prepare, submit, completionFocus) => {
    for (const [path, close] of dialogPaths(name, submit)) {
      await cycle(name, 'dialog', path, name, async () => {
        await trigger();
        await expect(page.getByRole('dialog', { name, exact: true })).toBeVisible();
        await prepare(path === 'completion');
      }, close);
      if (path === 'completion') {
        await expect(completionFocus()).toBeFocused();
        focusLandings.push({ action: `${name}: completed`, focus: await describeFocus(page) });
      }
    }
  };
  // Another tenant: Rename tenant, then Suspend tenant (its completion removes the footer actions).
  await press(row('Partner pilot'));
  let drawer = drawerOf('Partner pilot');
  await expect(drawer).toBeVisible();
  expected.mounts.push({ slot: 'drawer', starting: true });
  const footer = name => page.locator(`${DRAWER} [data-slot="drawer-footer"]`).getByRole('button', { name, exact: true });
  await dialogCycles('Rename tenant', () => press(footer('Rename tenant…')), async complete => {
    if (complete) await page.getByRole('dialog', { name: 'Rename tenant', exact: true }).getByRole('textbox').fill('Partner programme');
  }, () => press(page.getByRole('dialog', { name: 'Rename tenant', exact: true }).getByRole('button', { name: 'Rename tenant', exact: true })),
  () => footer('Rename tenant…'));
  drawer = drawerOf('Partner programme');
  await expect(drawer).toBeVisible();
  await dialogCycles('Suspend tenant', () => press(footer('Suspend tenant…')), async complete => {
    if (complete) await page.getByRole('dialog', { name: 'Suspend tenant', exact: true }).getByRole('checkbox').check();
  }, () => press(page.getByRole('dialog', { name: 'Suspend tenant', exact: true }).getByRole('button', { name: 'Suspend tenant', exact: true })),
  () => footer('Close'));
  await page.keyboard.press('Escape');
  await expect(page.locator(DRAWER)).toHaveCount(0);
  expected.endings.push(['drawer', true, 'Partner programme', true]);
  // The selected tenant: Add member, Change role and Remove from tenant (its completion removes the member's row).
  await press(row('Lesur research'));
  drawer = drawerOf('Lesur research');
  await expect(drawer.getByRole('table', { name: 'Tenant members', exact: true })).toBeVisible();
  expected.mounts.push({ slot: 'drawer', starting: true });
  const dialog = name => page.getByRole('dialog', { name, exact: true });
  await dialogCycles('Add member', () => press(drawer.getByRole('button', { name: 'Add member', exact: true })), async complete => {
    if (!complete) return;
    await dialog('Add member').getByRole('textbox', { name: 'User ID', exact: true }).fill(id(32));
    await dialog('Add member').getByRole('textbox', { name: 'Reason (recorded in the audit)', exact: true }).fill('Joins the study');
  }, () => press(dialog('Add member').getByRole('button', { name: 'Add member', exact: true })),
  () => drawer.getByRole('button', { name: 'Add member', exact: true }));
  await expect(drawer.getByRole('row', { name: new RegExp(id(32)) })).toBeVisible();
  const actionsFor = name => drawer.getByRole('button', { name: `Actions for ${name}`, exact: true });
  const fromMenu = async (name, item) => { await press(actionsFor(name)); await page.getByRole('menuitem', { name: item, exact: true }).press('Enter'); };
  await dialogCycles('Change role', () => fromMenu('amelie.durand@lesur.example', 'Make manager…'), async complete => {
    if (complete) await dialog('Change role').getByRole('textbox').fill('Second reviewer');
  }, () => press(dialog('Change role').getByRole('button', { name: 'Make manager', exact: true })),
  () => actionsFor('amelie.durand@lesur.example'));
  await expect(drawer.getByRole('row', { name: /amelie.durand/ })).toContainText('Manager');
  await dialogCycles('Remove from tenant', () => fromMenu('amelie.durand@lesur.example', 'Remove from tenant…'), async complete => {
    if (!complete) return;
    await dialog('Remove from tenant').getByRole('textbox').fill('Left the project');
    await dialog('Remove from tenant').getByRole('checkbox').check();
  }, () => press(dialog('Remove from tenant').getByRole('button', { name: 'Remove from tenant', exact: true })),
  () => drawer.getByRole('heading', { name: 'Members', exact: true }));
  await expect(drawer.getByRole('row', { name: /amelie.durand/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.locator(DRAWER)).toHaveCount(0);
  expected.endings.push(['drawer', true, 'Lesur research', true]);
  // The sidebar's tenant menu (a DS DropdownMenu): Escape and a click outside it.
  const MENU = '[data-slot="menu-popup"]';
  const trigger = tenantMenu(page).getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true });
  for (const [path, close] of [['Escape', () => page.keyboard.press('Escape')], ['outside click', () => page.mouse.click(800, 450)]]) {
    const opening = summarize(await sample(page, MENU, () => press(trigger)), 'open');
    const closing = summarize(await sample(page, MENU, close), 'close');
    await expect(page.locator(MENU)).toHaveCount(0);
    measured.push({ overlay: 'Tenant menu', path, open: opening, close: closing });
  }
  // Every popup was added with the DS starting style (none mounted already open) and kept, with its title and content,
  // while it carried the ending style (none unmounted on close), then removed. Dialog cycles sit between their drawer's.
  const overlays = await page.evaluate(() => window.__overlays);
  const order = endings => endings.map(({ slot, attached, title, content }) => [slot, attached, title, content]);
  expect(overlays.mounts.every(mount => mount.starting)).toBe(true);
  expect(overlays.mounts).toHaveLength(expected.mounts.length);
  expect(order(overlays.endings).sort()).toEqual([...expected.endings].sort());
  fs.mkdirSync(EVIDENCE, { recursive: true });
  fs.writeFileSync(path.join(EVIDENCE, `tenant-overlay-motion-${reducedMotion}.json`), `${JSON.stringify({ measured, focusLandings }, null, 2)}\n`);
});

// #1740 R1-F1: several memberships sign in without a selected tenant (only a unique active membership is chosen
// at sign-in), and creating a tenant adds one. The Portal offers the choice and switches through /browser/tenant.
async function serveSelection(page, choices, posts) {
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: choices } });
    posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: 'ok', tenant_id: posts.at(-1).tenant_id } });
  });
}
const choices = [{ tenant_id: id(201), name: 'Lesur research' }, { tenant_id: id(202), name: 'Partner pilot' }];

test('#1740 a session without a tenant is told so and chooses one; the switch reloads on the new session', async ({ page }) => {
  const state = await harness(page, 'light', { session: session({ tenant_id: null, tenant_name: null }), access: access(false) });
  const posts = [];
  // R1-F1 (PR #2280): the first read of the memberships fails. That is not "no tenant": the menu says the tenants
  // could not be read and offers a retry, and the choice comes back without reloading the page.
  let failing = true;
  const reads = [];
  await serveSelection(page, choices, posts);
  // Registered last, so it answers first; a served read falls back to serveSelection.
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, route => {
    if (route.request().method() !== 'GET') return route.fallback();
    reads.push(failing ? 'failed' : 'served');
    return failing ? route.fulfill({ status: 503, json: { error: 'auth_runtime_adapter' } }) : route.fallback();
  });
  const navigations = [];
  page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
  await page.goto(`${ORIGIN}/#/account`);
  await inShell(page);
  const unavailable = tenantMenu(page).getByText('Tenants unavailable', { exact: true });
  await expect(unavailable).toBeVisible();
  await expect(tenantMenu(page).getByText('No tenant available', { exact: true })).toHaveCount(0);
  expect(reads.every(read => read === 'failed')).toBe(true);
  const loads = navigations.length;
  failing = false;
  await tenantMenu(page).getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(unavailable).toHaveCount(0);
  expect(navigations.length).toBe(loads);
  // #2191: the choice is the sidebar's tenant menu, which says a tenant is to be chosen; Account has no chooser.
  const chooser = tenantMenu(page).getByRole('button', { name: 'Choose a tenant', exact: true });
  await expect(chooser).toBeVisible();
  await expect(page.locator('#identityBlock').getByRole('link', { name: 'Choose a tenant', exact: true })).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'Choose a tenant', exact: true })).toHaveCount(0);
  await chooser.click();
  await expect(page.getByRole('menuitem')).toHaveText(['Lesur research', 'Partner pilot']);
  expect(posts).toEqual([]);
  state.session = session({ tenant_id: id(202), tenant_name: 'Partner pilot' });
  const reloaded = page.waitForEvent('framenavigated');
  await page.getByRole('menuitem', { name: 'Partner pilot', exact: true }).click();
  await reloaded;
  expect(posts).toEqual([{ tenant_id: id(202) }]);
  await inShell(page);
  await expect(tenantMenu(page).getByRole('button', { name: 'Tenant Partner pilot, switch tenant', exact: true })).toBeVisible();
  await expect(tenantMenu(page).getByRole('button', { name: 'Choose a tenant', exact: true })).toHaveCount(0);
});

test('#1740 an operator with several tenants switches from the sidebar menu; a single tenant shows no switcher', async ({ page }) => {
  await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  const posts = [];
  await serveSelection(page, choices, posts);
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  // #2191: Users & Groups (as Account and Tenants) has no switcher of its own any more.
  await expect(page.getByRole('region', { name: 'Tenant', exact: true })).toHaveCount(0);
  const tenant = tenantMenu(page);
  await expect(tenant).toContainText('Lesur research');
  await tenant.getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true }).click();
  await expect(page.getByRole('menuitem')).toHaveText(['Partner pilot']);
  await page.keyboard.press('Escape');
  await page.unroute(`${ORIGIN}/api/auth17/browser/tenant`);
  await serveSelection(page, [choices[0]], posts);
  await page.reload();
  await inShell(page);
  await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toBeVisible();
  // A single tenant is named, with nothing to choose.
  await expect(tenantMenu(page)).toContainText('Lesur research');
  await expect(tenantMenu(page).getByRole('button')).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'Tenant', exact: true })).toHaveCount(0);
  expect(posts).toEqual([]);
});

// #1740 R2: a switch takes the screen's exclusive lock both ways, and a newly created tenant is offered at once.
test('#1740 a pending tenant switch blocks identity changes, and a shown secret blocks the switch', async ({ page }) => {
  const agent = { agent_id: id(41), display_name: 'Research assistant', status: 'active', association_kind: 'none', associated_principal_id: null,
    association_revision: 0, creator: { kind: 'user', user_id: id(2) }, effective_rights: [] };
  const state = await harness(page, 'light', { session: tenantOperator(), access: { ...access(true), agents: [agent] } });
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const posts = [];
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: choices } });
    posts.push(route.request().postDataJSON()); await held;
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => route.fulfill({ json: { status: 'committed', credential_id: id(951), secret: 'hm_switch_guard' } }));
  await page.goto(`${ORIGIN}/#/identity/agents`);
  await inShell(page);
  const tenant = tenantMenu(page);
  await expect(tenant.getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true })).toBeEnabled();
  // A shown one-time secret blocks the chosen switch.
  await page.getByRole('button', { name: 'Issue credential', exact: true }).click();
  const issue = page.getByRole('dialog', { name: 'Issue credential', exact: true });
  await issue.getByRole('combobox', { name: 'Agent', exact: true }).click();
  await page.getByRole('option', { name: 'Research assistant', exact: true }).click();
  await issue.getByRole('button', { name: 'Issue credential', exact: true }).click();
  const secret = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(secret).toBeVisible();
  // The page under the modal leaves the accessibility tree, so the menu trigger is found by its text.
  await expect(page.locator('#identityBlock button', { hasText: 'Lesur research' })).toBeDisabled();
  await secret.getByRole('button', { name: 'I have saved it', exact: true }).click();
  // A pending switch blocks every identity change and the screen refresh until it settles.
  await switchTo(page, 'Partner pilot');
  await expect.poll(() => posts.length).toBe(1);
  await expect(tenant.getByRole('button', { name: /Switching/ })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Issue credential', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Create agent', exact: true })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Refresh access', exact: true })).toBeDisabled();
  // R4-1: the shell's Refresh would rebuild the screen unlocked; it is held while the switch is pending.
  const reads = [];
  page.on('request', request => { if (/\/browser\/(access|tenant)$/.test(request.url()) && request.method() === 'GET') reads.push(request.url()); });
  await page.locator('#portalRefresh').click();
  await expect(page.getByText('The tenant switch is not finished')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Issue credential', exact: true })).toBeDisabled();
  expect(reads).toEqual([]);
  // A session reconciliation asked meanwhile waits, then runs once the refusal releases the switch.
  const sessionReads = () => state.requests.filter(request => request === 'GET /api/auth17/browser/session').length;
  const before = sessionReads();
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.getByRole('button', { name: 'Issue credential', exact: true })).toBeDisabled();
  expect(sessionReads()).toBe(before);
  release();
  await expect(tenant.getByRole('alert')).toContainText('does not authorize');
  await expect(page.getByRole('button', { name: 'Issue credential', exact: true })).toBeEnabled();
  await expect.poll(sessionReads).toBe(before + 1);
  // A refusal releases the session lock: navigation works again.
  await expect(page.getByText('The tenant switch is not finished')).toHaveCount(0);
  await (await navLink(page, 'Account')).click();
  await expect.poll(() => hash(page)).toBe('#/account');
});

// #1740 R7: Web Locks need a secure context (production serves HTTPS; the session cookies are Secure), which
// the synthetic http origin is not. The pages of one test context share a lock manager kept by the test, with
// the Web Locks semantics the shell uses: exclusive, `ifAvailable`, released when the callback settles or the
// page leaves.
async function sharedLocks(context) {
  const locks = new Map();
  let next = 0;
  const lock = name => locks.get(name) || locks.set(name, { owner: null, waiters: [] }).get(name);
  const handOver = entry => {
    const waiter = entry.waiters.shift();
    entry.owner = waiter ? { page: waiter.page, id: ++next } : null;
    waiter?.resolve(entry.owner.id);
  };
  const leave = page => { for (const entry of locks.values()) {
    entry.waiters = entry.waiters.filter(waiter => waiter.page !== page);
    if (entry.owner?.page === page) handOver(entry);
  } };
  context.on('page', page => { page.on('domcontentloaded', () => leave(page)); page.on('close', () => leave(page)); });
  for (const page of context.pages()) { page.on('domcontentloaded', () => leave(page)); page.on('close', () => leave(page)); }
  await context.exposeBinding('__hmLock', ({ page }, operation, name, value) => {
    const entry = lock(name);
    if (operation === 'release') { if (entry.owner?.id === value) handOver(entry); return null; }
    if (!entry.owner) { entry.owner = { page, id: ++next }; return entry.owner.id; }
    if (value) return null;
    return new Promise(resolve => entry.waiters.push({ page, resolve }));
  });
  await context.addInitScript(() => {
    if (navigator.locks) return;
    const shared = { async request(name, options, callback) {
      if (typeof options === 'function') { callback = options; options = {}; }
      const id = await window.__hmLock('acquire', name, !!options.ifAvailable);
      if (id === null) return callback(null);
      try { return await callback({ name, mode: 'exclusive' }); } finally { await window.__hmLock('release', name, id); }
    } };
    Object.defineProperty(Navigator.prototype, 'locks', { configurable: true, get: () => shared });
  });
  return { held: () => [...locks.values()].filter(entry => entry.owner).length };
}

// #1740 R7: tabs share the session cookie. A renewal sent by another tab may answer after a switch and restore
// the old session's cookie, so the switch waits for it and then holds the cookie until it settles.
test('#1740 a renewal still answering in another tab precedes the tenant switch', async ({ page, context }) => {
  const events = [];
  const cookieLock = await sharedLocks(context);
  const other = await context.newPage();
  // A session ID makes the shell renew the session on activity.
  await harness(other, 'light', { session: { ...tenantOperator(), session_id: id(301) }, access: access(true) });
  let answerRenewal;
  const renewal = new Promise(resolve => { answerRenewal = resolve; });
  await other.route(`${ORIGIN}/api/auth17/browser/activity`, async route => {
    events.push('renewal sent'); await renewal; events.push('renewal answered');
    return route.fulfill({ json: { expires_at_utc: new Date(Date.now() + 3600e3).toISOString() } });
  });
  await other.goto(`${ORIGIN}/#/account`);
  await other.getByRole('heading', { name: 'Account', exact: true }).click();
  await expect.poll(() => events).toEqual(['renewal sent']);
  await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const posts = [];
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: choices } });
    posts.push(route.request().postDataJSON()); events.push('switch sent'); await held;
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  const tenant = tenantMenu(page);
  await switchTo(page, 'Partner pilot');
  await expect(tenant.getByRole('button', { name: /Switching/ })).toBeDisabled();
  await page.waitForTimeout(300);
  expect(posts).toEqual([]);
  answerRenewal();
  await expect.poll(() => posts.length).toBe(1);
  expect(events).toEqual(['renewal sent', 'renewal answered', 'switch sent']);
  // The refusal releases the cookie lock with the switch.
  release();
  await expect(tenant.getByRole('alert')).toContainText('does not authorize');
  expect(cookieLock.held()).toBe(0);
  await other.close();
});

// #1740 R8: tabs share the cookie jar. When another tab switches tenant, a screen still open on the old tenant
// writes with the CSRF token of the session it read, which the server no longer accepts, so nothing is applied
// to the new tenant; returning to the tab rebuilds it on the session the cookie now carries.
test('#1740 a screen left on the old tenant after another tab switched cannot change the new tenant', async ({ page }) => {
  // The session cookies are Secure, which the synthetic http origin cannot hold: the readable CSRF cookie of
  // the shared jar is served by the test.
  await page.addInitScript(() => {
    const native = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie');
    window.__csrf = 'csrf-session-a';
    Object.defineProperty(Document.prototype, 'cookie', { configurable: true,
      get() { return [native.get.call(this), `__Host-hivemind_csrf=${window.__csrf}`].filter(Boolean).join('; '); },
      set(value) { native.set.call(this, value); } });
  });
  const users = [{ user_id: id(2), display_email: 'owner@example.org', status: 'active', sign_in: {}, effective_rights: [] },
    { user_id: id(31), display_email: 'amelie.durand@lesur.example', status: 'active', sign_in: {}, effective_rights: [] }];
  const state = await harness(page, 'light', { session: tenantOperator(), access: { ...access(true), users } });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }, { tenant_id: id(202), name: 'Partner pilot', status: 'active' }];
  await serveTenants(page, tenants, [], () => null, [{ user_id: id(2), role: 'manager' }, { user_id: id(31), role: 'member' }]);
  // The server accepts only the CSRF token of the session the cookie carries.
  let accepted = 'csrf-session-a';
  const sent = [];
  const actions = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const token = route.request().headers()['x-hivemind-csrf']; sent.push(token);
    if (token !== accepted) return route.fulfill({ status: 403, json: { error: 'control_authority' } });
    const body = route.request().postDataJSON(); actions.push(body);
    return route.fulfill({ json: { status: 'committed', parent_request_id: body.parent_request_id } });
  });
  const removeAmelie = async () => {
    // #2191: the members are in the current tenant's drawer.
    const drawer = page.getByRole('dialog', { name: 'Lesur research', exact: true });
    if (!await drawer.isVisible()) await openTenant(page, 'Lesur research');
    await drawer.getByRole('table', { name: 'Tenant members', exact: true }).getByRole('button', { name: 'Actions for amelie.durand@lesur.example', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Remove from tenant…', exact: true }).click();
    const remove = page.getByRole('dialog', { name: 'Remove from tenant', exact: true });
    await remove.getByRole('textbox', { name: 'Reason (recorded in the audit)', exact: true }).fill('Left the project');
    await remove.getByRole('checkbox').check();
    await remove.getByRole('button', { name: 'Remove from tenant', exact: true }).click();
    return remove;
  };
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  await expect(await openTenant(page, 'Lesur research')).toContainText('Members');
  // Another tab switches to Partner pilot: the server rotates the session and the shared jar holds the new cookies.
  state.session = session({ operator_scope: 'deployment_operator', operator_available: true, tenant_id: id(202), tenant_name: 'Partner pilot' });
  accepted = 'csrf-session-b';
  await page.evaluate(() => { window.__csrf = 'csrf-session-b'; });
  const remove = await removeAmelie();
  await expect(remove.getByRole('alert')).toContainText('does not authorize');
  expect(sent).toEqual(['csrf-session-a']);
  expect(actions).toEqual([]);
  await page.keyboard.press('Escape');
  // Returning to the tab rebuilds the shell on the session the cookie carries, and writes follow it.
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await expect(tenantMenu(page)).toContainText('Partner pilot');
  // The screen was rebuilt on that session: its drawer closed with it, and the list is read again.
  await expect(page.getByRole('dialog', { name: 'Lesur research', exact: true })).toHaveCount(0);
  await expect(page.getByRole('table', { name: 'Tenants', exact: true })).toBeVisible();
  await expect(await removeAmelie()).toHaveCount(0);
  expect(sent).toEqual(['csrf-session-a', 'csrf-session-b']);
  expect(actions.map(action => action.request.tag)).toEqual(['tenant_member_remove']);
});

test('#1740 a created tenant is offered by the switcher without reloading', async ({ page }) => {
  await harness(page, 'light', { session: tenantOperator(), access: access(true) });
  const tenants = [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }];
  await serveTenants(page, tenants, []);
  // Memberships follow the tenants this operator created (creation makes them its first manager).
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, route => route.fulfill({ json: { tenants: tenants.map(({ tenant_id, name }) => ({ tenant_id, name })) } }));
  const navigations = [];
  page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
  await page.goto(`${ORIGIN}/#/operator/tenants`);
  await inShell(page);
  await expect(tenantMenu(page)).toContainText('Lesur research');
  await expect(tenantMenu(page).getByRole('button')).toHaveCount(0);
  const loads = navigations.length;
  await page.getByRole('button', { name: 'Create tenant', exact: true }).click();
  const create = page.getByRole('dialog', { name: 'Create tenant', exact: true });
  await create.getByRole('textbox', { name: 'Tenant name', exact: true }).fill('Field operations');
  await create.getByRole('button', { name: 'Create tenant', exact: true }).click();
  await expect(create).toHaveCount(0);
  await tenantMenu(page).getByRole('button', { name: 'Tenant Lesur research, switch tenant', exact: true }).click();
  await expect(page.getByRole('menuitem')).toHaveText(['Field operations']);
  expect(navigations.length).toBe(loads);
});

// #1740 R3-1: a switch whose outcome is uncertain (rotation committed, response body lost) keeps the lock and
// reloads on the session the browser now holds, instead of releasing the screen under the old tenant.
test('#1740 an uncertain tenant switch never releases the screen under the old tenant', async ({ page }) => {
  // A session ID makes the shell renew the session on activity.
  const state = await harness(page, 'light', { session: { ...tenantOperator(), session_id: id(301) }, access: access(true) });
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const posts = [];
  const events = [];
  // R6: the first activity renewal (sent on the first interaction) is still in flight when the switch starts;
  // its reply would set the old session's cookie, so the switch request must follow it.
  let answerRenewal;
  const renewal = new Promise(resolve => { answerRenewal = resolve; });
  await page.route(`${ORIGIN}/api/auth17/browser/activity`, async route => {
    events.push('renewal sent'); await renewal; events.push('renewal answered');
    return route.fulfill({ json: { expires_at_utc: new Date(Date.now() + 3600e3).toISOString() } });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/tenant`, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { tenants: choices } });
    posts.push(route.request().postDataJSON()); events.push('switch sent');
    // The server committed the rotation and revoked the old session; the reply that carries the new cookie
    // is held, then its body is cut before the client can read it.
    state.session = null;
    await held;
    state.session = session({ operator_scope: 'deployment_operator', operator_available: true, tenant_id: id(202), tenant_name: 'Partner pilot' });
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":' });
  });
  // History on both sides of the screen: Account, Users & Groups, Account, then Back to Users & Groups.
  await page.goto(`${ORIGIN}/#/account`);
  await inShell(page);
  await (await navLink(page, 'Users & Groups')).click();
  await expect.poll(() => hash(page)).toBe('#/identity');
  await (await navLink(page, 'Account')).click();
  await expect.poll(() => hash(page)).toBe('#/account');
  await page.evaluate(() => history.back());
  await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toBeVisible();
  const tenant = tenantMenu(page);
  await expect.poll(() => events).toEqual(['renewal sent']);
  // R6: a session reconciliation already reading when the switch starts answers only after the old session
  // has been revoked; it applies nothing while the switch is pending.
  let answerRead;
  state.hold = new Promise(resolve => { answerRead = resolve; });
  const reading = page.waitForRequest(request => request.url().endsWith('/browser/session'));
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await reading;
  await switchTo(page, 'Partner pilot');
  await expect(tenant.getByRole('button', { name: /Switching/ })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Create local user', exact: true })).toBeDisabled();
  await page.waitForTimeout(300);
  expect(posts).toEqual([]);
  answerRenewal();
  await expect.poll(() => posts.length).toBe(1);
  expect(events).toEqual(['renewal sent', 'renewal answered', 'switch sent']);
  state.hold = null; answerRead();
  await expect.poll(() => state.requests.filter(request => request === 'GET /api/auth17/browser/session').length).toBeGreaterThan(0);
  await overlayHidden(page);
  await expect(page.getByRole('button', { name: 'Create local user', exact: true })).toBeDisabled();
  // R4-1: the rotation is committed and its reply is held. No route replacement may mount a screen that
  // reads the old tenant: in-app links, the shell's Refresh, Forward and Back all keep this locked screen.
  const reads = [];
  page.on('request', request => { if (/\/browser\/(session|access|tenant)$/.test(request.url()) && request.method() === 'GET') reads.push(request.url()); });
  // R5: returning to the tab reconciles the session, which would read the old one as revoked and open
  // sign-in over the pending switch. The reconciliation waits for the switch to settle.
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await (await navLink(page, 'Account')).click();
  await page.locator('#portalRefresh').click();
  await traverse(page, 1);
  await traverse(page, -2);
  await expect(page.getByText('The tenant switch is not finished')).toBeVisible();
  await expect.poll(() => hash(page)).toBe('#/identity');
  await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Create local user', exact: true })).toBeDisabled();
  await expect(tenant.getByRole('button', { name: /Switching/ })).toBeDisabled();
  await overlayHidden(page);
  expect(reads).toEqual([]);
  const reloaded = page.waitForEvent('framenavigated');
  release();
  await reloaded;
  await inShell(page);
  await expect(tenantMenu(page).getByRole('button', { name: 'Tenant Partner pilot, switch tenant', exact: true })).toBeVisible();
  expect(page.url()).toBe(`${ORIGIN}/#/identity`);
  expect(posts).toEqual([{ tenant_id: id(202) }]);
});

// ── #1741: Dashboard reference gate for Account ──────────────────────────────────────────────────
// The existing shell capture above covers the operator's Personal space and Security with empty data.
// This one adds every offered Account tab for the operator (ledger personal space), a person with no
// access yet (store, none) and a delegated manager with realistic resources (store, active), then
// Security for each sign-in case, at the reference sizes in both themes.
const delegatedView = () => {
  const view = populated();
  return { ...view, operator: false, scopes: access(false).scopes, personal_spaces: [PERSONAL],
    agents: [...view.agents, ...accountCredentials.agents], credentials: [...view.credentials, ...accountCredentials.credentials],
    users: view.users.map(row => row.user_id === id(2) ? { ...row, sign_in: { local: 'active', external: 1 } } : row) };
};
const ACCOUNT_ROLES = [
  ['operator', () => operator(), () => ({ ...access(true), users: [own({ local: null, external: 1 })] }), ['Personal space', 'Agents', 'Security']],
  ['no-access', () => session({ personal_space: 'none' }), () => ({ ...access(false), spaces: [] }), ['Personal space', 'Agents', 'Security']],
  ['delegated', () => session({ personal_space: 'active', tenant_name: 'Lesur research' }), delegatedView,
    ['Personal space', 'Agents', 'Security', 'Groups', 'Projects and rights']],
];

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`#1741 every Account tab for each role and sign-in case ${viewport.width} ${theme}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    fs.mkdirSync(EVIDENCE, { recursive: true });
    const state = await harness(page, theme, {});
    const open = async (who, view, route) => {
      state.session = who; state.access = view;
      await page.goto('about:blank');
      await page.goto(`${ORIGIN}/#/account${route}`);
      await inShell(page);
    };
    const capture = async name => {
      await settle(page);
      await noHorizontalScroll(page);
      expect(await smallTouchTargets(page, '#identityPage :is(button, [role="tab"])')).toEqual([]);
      await page.screenshot({ path: path.join(EVIDENCE, `ds-account-${name}-${viewport.width}-${theme}.png`), fullPage: true, animations: 'disabled' });
    };
    for (const [role, who, view, tabs] of ACCOUNT_ROLES) {
      await open(who(), view(), '');
      await expect(page.getByRole('tablist', { name: 'Account sections', exact: true }).getByRole('tab')).toHaveText(tabs);
      await expect(page.getByText('You are signed in, but have no access yet', { exact: true })).toHaveCount(role === 'no-access' ? 1 : 0);
      for (const label of tabs) {
        await page.getByRole('tab', { name: label, exact: true }).click();
        await expect(page.getByRole('tab', { name: label, exact: true })).toHaveAttribute('aria-selected', 'true');
        if (label === 'Personal space') await compareDashboardDesignSystem(page, `1965-account-${role}-${viewport.width}`, null, {
          screen: 'access', scope: '#identityPage :is([data-slot="card-title"], [data-slot="card-description"], [data-slot="table-head"])',
          minimum: 3, outputDir: EVIDENCE,
        });
        await capture(`${role}-${label.toLowerCase().replace(/[^a-z]+/g, '-')}`);
      }
    }
    for (const [name, item] of Object.entries(signInCases)) {
      await open(item.session(), { ...access(false), users: [own(item.signIn)] }, '/security');
      await expect(page.getByRole('heading', { name: 'Sign-in', exact: true })).toBeVisible();
      await capture(`security-${name}`);
    }
    expect(state.portal.unexpected).toEqual([]);
  });
}

// #1741 assembled acceptance of the three design-system lots (#1739, #1740, #1741) on one built bundle and
// one browser session: the normal shell, Configuration with a global draft, every operator Identity tab with
// a grant and a one-time credential secret, then Account; then an ordinary person and a delegated manager
// see Account only. Each screen's detailed states keep their own proofs (configuration_1390, the #1740 cases
// above, admin_local_login_1598 and admin_step_up_1665); this is the integration journey across them.
const CONFIGURATION = JSON.parse(fs.readFileSync(new URL('./fixtures/configuration-1390.json', import.meta.url)));
test('#1741 assembled: shell, Configuration, Users & Groups, Account, then ordinary and delegated visibility', async ({ page }) => {
  await page.setViewportSize(views[0]);
  fs.mkdirSync(EVIDENCE, { recursive: true });
  // A modal covers the viewport only, so it is captured without the full page.
  const shot = (name, fullPage = true) => page.screenshot({ path: path.join(EVIDENCE, `assembled-${name}-1440-light.png`), fullPage, animations: 'disabled' });
  const state = await harness(page, 'light', { session: operator(), access: populated() });
  await serveTenants(page, [{ tenant_id: id(201), name: 'Lesur research', status: 'active' }], []);
  const configuration = [];
  await page.route(`${ORIGIN}/api/tool`, async route => {
    const call = route.request().postDataJSON();
    if (call.tool !== 'admin_configuration') return route.fallback();
    configuration.push(call.arguments);
    const data = structuredClone(CONFIGURATION);
    if (call.arguments.changes) data.draft = { env: "BANK_FILE_MAX_SIZE='42000'\n", assignments: { BANK_FILE_MAX_SIZE: 42000 }, removals: [], services: ['core'],
      message: 'Preview only. Process environment takes precedence over .env; restart after deployment. Nothing was applied.' };
    return route.fulfill({ json: data });
  });
  const actions = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON(); actions.push(body);
    if (body.route === 'grants') state.access.grants.push({ grant_id: id(104), recipient_kind: body.request.recipient_kind, recipient_id: body.request.recipient_id,
      resource_kind: body.request.resource.resource_kind, resource_id: body.request.resource.resource_id, actions: ['read'], status: 'active' });
    return route.fulfill({ json: body.route === 'credentials' ? { status: 'committed', credential_id: id(105), secret: 'hm_assembled_once' } : { status: 'committed' } });
  });

  // The normal shell, then Configuration from Platform Ops: a global draft is previewed, never applied.
  await page.goto(`${ORIGIN}/`);
  await overlayHidden(page);
  await expect(page.locator('#dashPage')).toBeVisible();
  await (await navLink(page, 'Configuration')).click();
  await expect.poll(() => hash(page)).toBe('#/operator/configuration');
  await page.getByRole('tab', { name: 'Memory', exact: true }).click();
  const row = page.locator('[data-config-key="BANK_FILE_MAX_SIZE"]');
  await row.getByRole('button', { name: 'Details · MID file compaction threshold', exact: true }).click();
  await row.getByRole('textbox').fill('42000');
  await page.getByRole('button', { name: 'Validate .env preview', exact: true }).click();
  await expect(page.locator('#configurationPage')).toContainText('Preview only');
  expect(configuration.at(-1)).toEqual({ changes: { BANK_FILE_MAX_SIZE: 42000 } });
  await shot('1-configuration-draft');

  // Users & Groups: every operator tab and a one-time secret; then a grant in Memory Operations (#2195), where the
  // operator now grants space and project access.
  await (await navLink(page, 'Users & Groups')).click();
  await expect.poll(() => hash(page)).toBe('#/identity');
  await inShell(page);
  for (const [, label] of TENANT_TABS) {
    await page.getByRole('tab', { name: label, exact: true }).click();
    await expect(page.getByRole('tab', { name: label, exact: true })).toHaveAttribute('aria-selected', 'true');
  }
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  await page.getByRole('button', { name: 'Issue credential', exact: true }).click();
  const issue = page.getByRole('dialog', { name: 'Issue credential', exact: true });
  await issue.getByRole('combobox', { name: 'Agent', exact: true }).click();
  // The operator can issue for the standalone runner. The linked assistant belongs to another user.
  await expect(page.getByRole('option', { name: 'Research assistant', exact: true })).toHaveCount(0);
  await page.getByRole('option', { name: 'Nightly consolidation runner', exact: true }).click();
  await issue.getByRole('button', { name: 'Issue credential', exact: true }).click();
  const secret = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(secret.getByLabel('One-time token', { exact: true })).toHaveValue('hm_assembled_once');
  expect(actions.at(-1)).toMatchObject({ route: 'credentials', request: { agent_id: id(42) } });
  await shot('2-identity-secret', false);
  await secret.getByRole('button', { name: 'I have saved it', exact: true }).click();
  await expect(secret).toHaveCount(0);
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value === 'hm_assembled_once'))).toBe(false);

  // Memory Operations, from Platform Ops: a grant on a space, with its audit purpose (formerly under Projects and rights).
  await serveMemoryOperations(page, { posts: actions });
  await (await navLink(page, 'Memory Operations')).click();
  await expect.poll(() => hash(page)).toBe('#/operator/memory');
  await inShell(page);
  await page.getByRole('table', { name: 'Spaces by project', exact: true }).getByRole('row', { name: 'billing-api, open space', exact: true }).click();
  const spaceDrawer = page.getByRole('dialog', { name: 'billing-api', exact: true });
  await spaceDrawer.getByRole('tab', { name: 'Access', exact: true }).click();
  await spaceDrawer.getByRole('button', { name: 'Grant access…', exact: true }).click();
  const grant = page.getByRole('dialog', { name: 'Grant access', exact: true });
  await grant.getByRole('combobox', { name: 'Recipient type', exact: true }).click();
  await page.getByRole('option', { name: 'User', exact: true }).click();
  await grant.getByRole('combobox', { name: 'Recipient', exact: true }).click();
  await page.getByRole('option', { name: /kenji\.sato/ }).click();
  await grant.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('On-call rotation');
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(grant).toHaveCount(0);
  expect(actions.at(-1)).toMatchObject({ route: 'grants', request: { recipient_kind: 'user', recipient_id: id(32), purpose: 'On-call rotation',
    resource: { resource_kind: 'space', resource_id: 'billing-api', actions: ['read'] } } });
  await expect(spaceDrawer.getByRole('table', { name: 'Direct access', exact: true })).toContainText('kenji.sato@lesur.example');
  await page.keyboard.press('Escape');
  await expect(spaceDrawer).toHaveCount(0);

  // Tenants, from Platform Ops: its own screen, without tabs.
  await (await navLink(page, 'Tenants')).click();
  await expect.poll(() => hash(page)).toBe('#/operator/tenants');
  await inShell(page);
  await expect(page.getByRole('heading', { level: 1, name: 'Tenants', exact: true })).toBeVisible();
  await expect(page.getByRole('tab')).toHaveCount(0);

  // Account, reached from the shell: the operator's own personal space, agents and security.
  await (await navLink(page, 'Account')).click();
  await expect.poll(() => hash(page)).toBe('#/account');
  await inShell(page);
  await expect(page.getByRole('tablist', { name: 'Account sections', exact: true }).getByRole('tab')).toHaveText(['Personal space', 'Agents', 'Security']);
  await page.getByRole('tab', { name: 'Security', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Sign-in', exact: true })).toBeVisible();
  await shot('3-account-security');
  expect(state.portal.unexpected).toEqual([]);

  // An ordinary person and a delegated manager: Account only, with the tabs their rights give them.
  for (const [who, view, tabs] of [[session(), { ...access(false), spaces: [] }, ['Personal space', 'Agents', 'Security']],
    [session({ personal_space: 'active' }), delegatedView(), ['Personal space', 'Agents', 'Security', 'Groups', 'Projects and rights']]]) {
    state.session = who; state.access = view;
    await page.goto('about:blank');
    await page.goto(`${ORIGIN}/#/operator/configuration`);
    await overlayHidden(page);
    for (const name of ['Configuration', 'Users & Groups', 'Tenants', 'Memory Operations']) await expect(page.getByRole('link', { name, exact: true })).toHaveCount(0);
    await page.goto(`${ORIGIN}/#/identity/projects`);
    await expect.poll(() => hash(page)).toMatch(/^#\/account/);
    await inShell(page);
    await expect(page.getByRole('tablist', { name: 'Account sections', exact: true }).getByRole('tab')).toHaveText(tabs);
  }
  await shot('4-delegated-account');
});

// #2195 (ACCESS-7): Memory Operations, a Platform Ops screen at `#/operator/memory`. It lists every space of the
// selected tenant by project, then the spaces in no project (personal spaces included), with their failures over a
// period; a space opens a drawer with its operations, its direct access and three operational settings. No memory
// content, no link to a note, a file or a search. Data: the synthetic operator read of fixtures/memory-operations.mjs.
const spacesTable = page => page.getByRole('table', { name: 'Spaces by project', exact: true });
const spaceRow = (page, name) => spacesTable(page).getByRole('row', { name: `${name}, open space`, exact: true });
const spaceDrawer = (page, name) => page.getByRole('dialog', { name, exact: true });
async function openMemoryOperations(page, state = {}) {
  await harness(page, 'light', { session: tenantOperator(), access: operatorAccess() });
  const served = await serveMemoryOperations(page, state);
  await page.goto(`${ORIGIN}/#/operator/memory`);
  await inShell(page);
  await expect(spacesTable(page)).toBeVisible();
  return served;
}

test('#2896 unresolved incidents survive a period change, expand and clear only on verified activation', async ({ page }) => {
  const data = operations();
  data.health_scope_complete = true;
  data.spaces.forEach(space => { space.health = { complete: true, incidents: [], memory_bytes: 1024, index: { state: 'ready', points_count: 45 } }; });
  await page.clock.install();
  const target = data.spaces[0];
  target.health.incidents = [{ kind: 'needs_rebuild', reason: 'static_profile_mismatch', rebuild: true }];
  for (const space of data.spaces.slice(1, 4)) space.health.incidents = [{ kind: 'capture_blocked', reason: 'invalid_output' }];
  await openMemoryOperations(page, { data });
  const incidents = page.locator('.hm-memops-incidents');
  await expect(incidents.locator('li')).toHaveCount(3);
  await expect(spaceRow(page, target.space_id).getByRole('cell').nth(3)).toHaveText('2');
  target.operations.consolidation.failed = 1; // The next history response covers only 24 hours.
  await page.getByRole('button', { name: '24 h', exact: true }).click();
  await incidents.getByRole('button', { name: 'View all 4 incidents' }).click();
  await expect(incidents.locator('li')).toHaveCount(4);
  await expect(spacesTable(page).getByRole('columnheader', { name: 'Recorded failures (24 hours)' })).toBeVisible();
  await expect(spaceRow(page, target.space_id).getByRole('cell').nth(3)).toHaveText('1');
  await expect(spaceRow(page, target.space_id).getByRole('cell').nth(4).locator('[data-slot="lozenge"][data-status="warning"]')).toHaveText('1 active');
  let finish;
  const held = new Promise(resolve => { finish = resolve; });
  await page.route('**/access/actions', async route => {
    const body = route.request().postDataJSON();
    expect(body.route).toBe('operator-archive-rebuild');
    expect(body.request).toEqual({ space_id: target.space_id, created_at: target.created_at });
    await held;
    target.health.incidents = [];
    target.health.index = { state: 'ready', points_count: 45, last_status: 'ok', last_at: new Date().toISOString() };
    await route.fulfill({ json: { status: 'completed' } });
  });
  await incidents.getByRole('button', { name: 'Rebuild index…' }).click();
  await page.getByRole('alertdialog').getByRole('button', { name: 'Rebuild index', exact: true }).click();
  await expect(page.getByRole('alertdialog')).toBeHidden();
  finish();
  await expect(incidents.getByText('3 spaces affected')).toBeVisible();
  await expect(incidents).toBeFocused();
  await expect(spaceRow(page, target.space_id)).toContainText('Index rebuilt');
  await expect(spaceRow(page, target.space_id).getByRole('cell').nth(4)).toHaveText('0');
  await page.clock.fastForward(6 * 60000);
  await expect(spaceRow(page, data.spaces[1].space_id).getByRole('cell').nth(4).locator('[data-slot="lozenge"][data-status="neutral"]')).toHaveText('1 last known');
  await expect(spaceRow(page, target.space_id).getByRole('cell').nth(4)).toHaveText('—');
});

test('#2896 large tenant scans every space independently of history and the displayed table page', async ({ page }) => {
  test.setTimeout(90000);
  const data = operations();
  const template = data.spaces[0];
  data.health_scope_complete = true;
  data.spaces = Array.from({ length: 1025 }, (_, i) => ({ ...template,
    space_id: 'billing-' + String(i).padStart(4, '0'), health: { complete: true, incidents: [] } }));
  data.spaces.at(-1).health.incidents.push({kind: 'needs_rebuild', rebuild: true});
  // An incomplete reading keeps the refresh control available after the first traversal.
  data.spaces[0].health.complete = false;
  let resume;
  const gate = new Promise(resolve => { resume = resolve; });
  let failOnce = true, holdSecondPass = false, continueSecondPass;
  const secondGate = new Promise(resolve => { continueSecondPass = resolve; });
  data.operations.as_of = new Date(Date.now() - 10 * 60000).toISOString();
  const state = await openMemoryOperations(page, { data,
    holdHealth: query => query.get('health_after') === 'billing-0007' ? (holdSecondPass ? secondGate : gate) : null,
    failHealth: query => {
      if (query.get('health_after') !== 'billing-0007' || !failOnce) return false;
      failOnce = false;
      return true;
    } });
  await expect(page.getByText('Checking spaces', {exact: false})).toBeVisible();
  await expect(spaceRow(page, 'billing-0000')).toBeVisible();
  await expect(spaceRow(page, 'billing-0000')).toContainText('Health partially verified');
  await expect(spaceRow(page, 'billing-0000').getByRole('cell').nth(4)).toHaveText('—');
  await page.getByRole('button', {name: '24 h', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Next', exact: true})).toBeEnabled();
  await page.getByRole('button', {name: 'Next', exact: true}).click();
  await expect(spaceRow(page, 'billing-0064')).toBeVisible();
  expect(state.healthReads.filter(q => q === 'health_after=')).toHaveLength(1);
  resume();
  const incidents = page.getByRole('region', {name: 'Current space health'});
  await expect(incidents.getByText('Space health could not be fully refreshed.')).toBeVisible();
  await incidents.getByRole('button', {name: 'Refresh space health'}).click();
  await expect(incidents.getByText('billing-1024')).toBeVisible({timeout: 60000});
  await expect(incidents.getByRole('button', {name:'Rebuild index…'})).toBeEnabled();
  expect(await spacesTable(page).getByRole('row').count()).toBeLessThan(70);
  expect(state.healthReads.filter(q => q === 'health_after=')).toHaveLength(1);
  expect(state.healthReads.filter(q => q.startsWith('health_after='))).toHaveLength(130);
  holdSecondPass = true;
  data.spaces[1].health = {complete: true, incidents: [{kind: 'index_unavailable'}]};
  data.spaces[0].health = {complete: true, incidents: [{kind: 'graph_unavailable'}]};
  data.spaces.at(-1).health.incidents = [];
  await incidents.getByRole('button', {name: 'Refresh space health'}).click();
  await expect(incidents.getByText('billing-0000')).toBeVisible();
  expect(state.healthReads.filter(q => q === 'health_after=')).toHaveLength(2);
  // Refresh while the second pass is in flight: finish it, then recheck early rows once.
  const reads = state.reads.length;
  await page.locator('.hm-identity-access').getByRole('button', {name: 'Refresh', exact: true}).click();
  await expect.poll(() => state.reads.length).toBeGreaterThan(reads);
  data.spaces[0].health = {complete: true, incidents: []};
  // The server no longer confirms this row. Its prior incident must disappear
  // and the coverage must remain incomplete.
  state.omitHealth = s => s.space_id === 'billing-0001';
  continueSecondPass();
  await expect(incidents.getByText('Space health is not fully verified.', {exact: true})).toBeVisible();
  await expect(incidents.getByText('billing-0001')).toHaveCount(0);
  await page.getByRole('button', {name: 'Previous', exact: true}).click();
  await expect(spaceRow(page, 'billing-0001').getByRole('cell').nth(4)).toHaveText('—');
  expect(state.healthReads.filter(q => q === 'health_after=')).toHaveLength(3);
});

test('#2195 Memory Operations lists spaces by project; distinguishes zero recorded failures from wholly unmeasured history; a personal space has no action', async ({ page }) => {
  const data = operations();
  data.health_scope_complete = true;
  data.spaces.forEach(space => { space.health = { complete: true, incidents: [] }; });
  data.spaces.find(space => space.kind === 'personal').health.graph_probe = 'not_applicable';
  const state = await openMemoryOperations(page, {data});
  await expect(page.getByText('No active incidents.', {exact: true})).toBeVisible();
  await expect(page.getByRole('heading', { level: 1, name: 'Memory Operations', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Memory Operations', exact: true })).toHaveAttribute('aria-current', 'page');
  expect(state.reads).toEqual(['7d']);
  // Projects by name with their spaces (a project without space too), then the spaces in no project, personal spaces included.
  await expect(spacesTable(page).locator('[data-slot="table-body"] > [data-slot="table-row"] > [data-slot="table-cell"]:first-child')).toHaveText([
    'Billing platform3 spaces', 'billing-api', 'billing-webhooks', 'tax-engine', 'Design system2 spaces', 'ds-storybook', 'ds-tokens',
    'ResearchNo space', 'No project2 spaces', 'camille-personalPersonal space of Camille Roy', 'research-notes']);
  // A project row opens its drawer; the "No project" row is a heading only.
  await expect(spacesTable(page).getByRole('row', { name: /, open project$/ })).toHaveCount(3);
  await expect(spacesTable(page).getByRole('columnheader', { name: 'Active incidents', exact: true })).toBeVisible();
  await expect(spaceRow(page, 'billing-api').getByRole('cell')).toHaveText(['billing-api', 'Not measuredSHORT + MID', 'Not measured', '2', '0', '5 h ago']);
  await expect(spaceRow(page, 'tax-engine').getByRole('cell')).toHaveText(['tax-engine', 'Not measuredSHORT + MID', 'Not measured', '5', '0', '26 h ago']);
  // Only recorded failures are counted. No measurements at all have a distinct empty state.
  await expect(spaceRow(page, 'research-notes').getByRole('cell')).toHaveText(['research-notes', 'Not measuredSHORT + MID', 'Not measured', '—', '0', '—']);
  await expect(spaceRow(page, 'billing-webhooks').getByRole('cell').nth(3)).toHaveText('0');
  await expect(spaceRow(page, 'ds-storybook').getByRole('cell').nth(3)).toHaveText('0');
  await expect(page.getByText('Some counts are incomplete', { exact: true })).toHaveCount(0);
  const viewport = page.viewportSize();
  const row = spaceRow(page, 'billing-api');
  for (const width of [390, 768, 1920]) {
    await page.setViewportSize({ width, height: viewport.height });
    expect((await row.boundingBox()).height).toBeGreaterThanOrEqual(44);
    const bounds = await row.evaluate(tr => {
      const table = tr.closest('.hm-memops-table').getBoundingClientRect();
      const cells = [...tr.querySelectorAll('[data-slot="table-cell"]')];
      return { nameWidth: cells[0].getBoundingClientRect().width,
        fits: cells.every(cell => cell.getBoundingClientRect().right <= table.right + 1) };
    });
    expect(bounds.nameWidth).toBeGreaterThan(100);
    expect(bounds.fits).toBe(true);
    for (const label of ['Recorded failures (7 days)', 'Active incidents']) {
      const content = await row.locator(`[data-count-label="${label}"]`).evaluate(cell => getComputedStyle(cell, '::before').content);
      if (width <= 768) expect(content).toContain(label);
      else expect(content).toBe('none');
    }
  }
  await page.setViewportSize(viewport);
  // The screen links to no note, file or search.
  await expect(page.locator('#identityPage').getByRole('link')).toHaveCount(0);

  await spaceRow(page, 'research-notes').click();
  let drawer = spaceDrawer(page, 'research-notes');
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole('table', { name: 'Operations', exact: true }).getByRole('row')).toHaveText([
    'OperationFailedLast failureLast failure category', 'Consolidation———', 'Compaction———', 'Ingestion———']);
  await expect(drawer.getByText(/\b0 of\b/)).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();

  // A measured space: failed of total per kind, the closed category code of each kind's last failure (a Badge), never an
  // error text; no count per category (the operator read has none).
  await spaceRow(page, 'tax-engine').click();
  drawer = spaceDrawer(page, 'tax-engine');
  const operationsTable = drawer.getByRole('table', { name: 'Operations', exact: true });
  await expect(operationsTable.getByRole('row')).toHaveText([
    'OperationFailedLast failureLast failure category', 'Consolidation4 of 1326 h agoinvalid_output', 'Compaction1 of 22 d agostorage_unavailable', 'Ingestion0 of 4——']);
  await expect(operationsTable.locator('[data-slot="badge"]')).toHaveText(['invalid_output', 'storage_unavailable']);
  await expect(drawer.getByRole('table', { name: 'Failure categories', exact: true })).toHaveCount(0);
  await expect(drawer.getByRole('link')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();

  // A personal space: nothing to grant, remove or change, and no way to its page.
  await spaceRow(page, 'camille-personal').click();
  drawer = spaceDrawer(page, 'camille-personal');
  await expect(drawer.getByText('Background Graph check does not apply to this space.')).toBeVisible();
  await expect(drawer).toContainText('Personal space of Camille Roy');
  const buttons = () => drawer.getByRole('button');
  await expect(buttons()).toHaveText(['', 'Close']);
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  await expect(drawer.getByText('A personal space belongs to its owner. Access to it cannot be granted, and it cannot be in a project.', { exact: true })).toBeVisible();
  await expect(buttons()).toHaveText(['', 'Close']);
  await drawer.getByRole('tab', { name: 'Settings', exact: true }).click();
  await expect(drawer.getByText('An operator cannot change the settings of a personal space.', { exact: true })).toBeVisible();
  await expect(buttons()).toHaveText(['', 'Close']);
  await expect(drawer.getByRole('link')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();

  // A partial outcome counts in the total, not in the failures, and is named under it.
  await spaceRow(page, 'ds-tokens').click();
  await expect(spaceDrawer(page, 'ds-tokens').getByRole('table', { name: 'Operations', exact: true }).getByRole('row').nth(1))
    .toHaveText('Consolidation0 of 151 partial result——');
  await page.keyboard.press('Escape');
  await expect(spaceDrawer(page, 'ds-tokens')).toBeHidden();

  // The period is read again from the server; the drawer says which one it shows.
  await page.getByRole('group', { name: 'Period', exact: true }).getByRole('button', { name: '30 days', exact: true }).click();
  await expect.poll(() => state.reads).toEqual(['7d', '30d']);
  await spaceRow(page, 'billing-api').click();
  await expect(spaceDrawer(page, 'billing-api')).toContainText('Last 30 days. Memory content is never shown here.');
  expect(state.posts).toEqual([]);
});

// #2195: the operator's former "Projects and rights" address opens Memory Operations in place of its own history entry, as
// #2189 did for Tenants; a delegated manager keeps the tab under Account (asserted in the #1741 assembled journey).
test('#2195 the former Projects and rights address opens Memory Operations; Back and Forward keep working', async ({ page }) => {
  await harness(page, 'light', { session: tenantOperator(), access: operatorAccess() });
  await serveMemoryOperations(page, {});
  await page.goto(`${ORIGIN}/#/identity/users`);
  await inShell(page);
  await page.evaluate(() => { location.hash = '#/identity/projects'; });
  await expect.poll(() => hash(page)).toBe('#/operator/memory');
  await expect(page.getByRole('heading', { level: 1, name: 'Memory Operations', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Memory Operations', exact: true })).toHaveAttribute('aria-current', 'page');
  await page.goBack();
  await expect.poll(() => hash(page)).toBe('#/identity/users');
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.goForward();
  await expect.poll(() => hash(page)).toBe('#/operator/memory');
  await expect(spacesTable(page)).toBeVisible();
  // A direct load of the former address, and a reload of the new one, land on the same screen.
  await page.goto('about:blank');
  await page.goto(`${ORIGIN}/#/identity/projects`);
  await inShell(page);
  await expect.poll(() => hash(page)).toBe('#/operator/memory');
  await expect(spacesTable(page)).toBeVisible();
  await page.reload();
  await inShell(page);
  await expect(spacesTable(page)).toBeVisible();
  await expect(page.getByRole('tab', { name: 'Projects and rights', exact: true })).toHaveCount(0);
});

test('#2195 grant, remove and the operator settings send the expected access actions; a stale setting is refused in its dialog', async ({ page }) => {
  const created = operations().spaces[0].created_at;
  const state = await openMemoryOperations(page, { answer: body => body.route === 'space-settings' && body.request.changes.mid_file_threshold_bytes === 8192
    ? { status: 503, error: 'control_conflict' } : null });
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  const sent = () => state.posts.map(({ route, request }) => ({ route, request }));
  await spaceRow(page, 'billing-api').click();
  const drawer = spaceDrawer(page, 'billing-api');
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  const direct = drawer.getByRole('table', { name: 'Direct access', exact: true });
  // People, groups and agents as accepted screens show them: avatar, name, kind as secondary text; the level as a Badge.
  await expect(direct.getByRole('row')).toHaveText(['RecipientAccessActions', 'Billing teamGroupRead + writeRemove…',
    'Camille RoyUserManageRemove…', 'codex-billingAgentRead + writeRemove…']);
  await expect(direct.locator('[data-slot="avatar"]')).toHaveCount(3);

  // Grant: a user with read, bound to the space incarnation read here, with its audit purpose.
  await drawer.getByRole('button', { name: 'Grant access…', exact: true }).click();
  const grant = page.getByRole('dialog', { name: 'Grant access', exact: true });
  await grant.getByRole('combobox', { name: 'Recipient type', exact: true }).click();
  await page.getByRole('option', { name: 'User', exact: true }).click();
  await grant.getByRole('combobox', { name: 'Recipient', exact: true }).click();
  // Someone who already has direct access is not offered again.
  await expect(page.getByRole('option')).toHaveText(['Owner', 'Inès Bernard', 'Sara Ndiaye']);
  await page.getByRole('option', { name: 'Sara Ndiaye', exact: true }).click();
  await grant.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Weekly billing review');
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(grant).toBeHidden();
  await expect(direct.getByRole('row', { name: /Sara Ndiaye/ })).toContainText('Read');
  // Remove: the grant the server re-reads, after the acknowledgement.
  await drawer.getByRole('button', { name: 'Remove access of codex-billing', exact: true }).click();
  // A consequential change is confirmed in the DS AlertDialog (R1-F2): the question, the consequence, Cancel then the verb.
  const remove = page.getByRole('alertdialog', { name: 'Remove this access?', exact: true });
  await expect(remove).toContainText('codex-billing loses direct access to billing-api.');
  await expect(remove.getByRole('button')).toHaveText(['Cancel', 'Remove access']);
  await remove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(remove).toBeHidden();
  await expect(direct.getByRole('row', { name: /codex-billing/ })).toHaveCount(0);

  // Settings: the values read are sent as `expected`, one setting family per request.
  await drawer.getByRole('tab', { name: 'Settings', exact: true }).click();
  const settings = drawer.getByRole('tabpanel', { name: 'Settings', exact: true });
  await expect(settings).toContainText('MID compaction threshold24 KB · instance default');
  await expect(settings).toContainText('MID to LONG archiveOn · instance default');
  await expect(settings).toContainText('Automatic consolidationOn · after 20 notes · instance default Waiting');
  await drawer.getByRole('button', { name: 'Change…', exact: true }).click();
  const threshold = page.getByRole('dialog', { name: 'MID compaction threshold', exact: true });
  await threshold.getByRole('combobox', { name: 'Threshold', exact: true }).click();
  await page.getByRole('option', { name: 'A value for this space', exact: true }).click();
  // A stale view: the server refuses with a conflict; the dialog stays open and says so, nothing is left unconfirmed.
  await threshold.getByRole('spinbutton', { name: 'Threshold in KB', exact: true }).fill('8');
  await threshold.getByRole('button', { name: 'Save threshold', exact: true }).click();
  await expect(threshold.getByText(/This space changed since it was read/)).toBeVisible();
  await expect(page.getByText('Unconfirmed operation', { exact: true })).toHaveCount(0);
  await threshold.getByRole('spinbutton', { name: 'Threshold in KB', exact: true }).fill('32');
  await threshold.getByRole('button', { name: 'Save threshold', exact: true }).click();
  await expect(threshold).toBeHidden();
  await expect(settings).toContainText('MID compaction threshold32 KB · this space');
  await drawer.getByRole('button', { name: 'Turn off for this space…', exact: true }).click();
  const archive = page.getByRole('alertdialog', { name: 'Turn off the MID to LONG archive?', exact: true });
  await archive.getByRole('button', { name: 'Turn off archive', exact: true }).click();
  await expect(archive).toBeHidden();
  await expect(settings).toContainText('MID to LONG archiveOff · this space');
  await drawer.getByRole('button', { name: 'Stop…', exact: true }).click();
  const stop = page.getByRole('alertdialog', { name: 'Stop automatic consolidation?', exact: true });
  await stop.getByRole('button', { name: 'Stop automatic consolidation', exact: true }).click();
  await expect(stop).toBeHidden();
  await expect(settings).toContainText('Automatic consolidationOff · this spaceOnly a space manager can turn it on.');

  // The project of a space (#2195, formerly "Assign space to project" under Projects and rights): chosen, then confirmed.
  const review = async (choice, action) => {
    const form = page.getByRole('dialog', { name: /^(Change project|Attach to a project)$/ });
    await form.getByRole('combobox', { name: 'Project', exact: true }).click();
    await page.getByRole('option', { name: choice, exact: true }).click();
    await form.getByRole('button', { name: 'Review change', exact: true }).click();
    const confirmation = page.getByRole('alertdialog', { name: 'Change the project of this space?', exact: true });
    await confirmation.getByRole('button', { name: action, exact: true }).click();
    await expect(confirmation).toBeHidden();
  };
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  const project = drawer.getByRole('tabpanel', { name: 'Access', exact: true });
  await expect(project).toContainText('ProjectBilling platform · its access applies to this space');
  await drawer.getByRole('button', { name: 'Change project…', exact: true }).click();
  await review('Design system', 'Move to project');
  await expect(drawer).toContainText('Project Design system');
  await drawer.getByRole('button', { name: 'Change project…', exact: true }).click();
  await review('No project', 'Detach from project');
  await expect(project).toContainText('ProjectNo project');
  await drawer.getByRole('button', { name: 'Attach to a project…', exact: true }).click();
  await review('Research', 'Attach to project');
  await expect(project).toContainText('ProjectResearch · its access applies to this space');
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();
  await expect(spacesTable(page).locator('[data-slot="table-body"] > [data-slot="table-row"] > [data-slot="table-cell"]:first-child').nth(6)).toHaveText('Research1 space');

  // Create project…, from the list (an operator-only route; formerly under Projects and rights).
  await page.getByRole('button', { name: 'Create project…', exact: true }).click();
  const create = page.getByRole('dialog', { name: 'Create project', exact: true });
  // Creating a project grants its creator nothing (store_create_resource since ACCESS-9, #2237): the dialog says so.
  await expect(create.getByText('A project groups spaces: access given to a project applies to every space in it. '
    + 'Creating a project gives you no access to it or to its spaces.', { exact: true })).toBeVisible();
  await expect(create).not.toContainText(/hold manage|you manage|gives you manage/i);
  await create.getByRole('textbox', { name: 'Project name', exact: true }).fill('Archive');
  await create.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Retired billing data');
  await create.getByRole('button', { name: 'Create project', exact: true }).click();
  await expect(create).toBeHidden();
  await expect(spacesTable(page).getByRole('row', { name: 'Archive, open project', exact: true })).toContainText('No space');

  // A project's access, in its drawer: listed as people, groups and agents; granted and removed there.
  await spacesTable(page).getByRole('row', { name: 'Billing platform, open project', exact: true }).click();
  const projectDrawer = spaceDrawer(page, 'Billing platform');
  const projectAccess = projectDrawer.getByRole('table', { name: 'Project access', exact: true });
  await expect(projectAccess.getByRole('row')).toHaveText(['RecipientAccessActions', 'Billing teamGroupReadRemove…', 'Camille RoyUserManageRemove…']);
  await expect(projectDrawer.getByRole('table', { name: 'Spaces in this project', exact: true }).getByRole('row')).toHaveText(['billing-webhooks', 'tax-engine']);
  await projectDrawer.getByRole('button', { name: 'Grant access…', exact: true }).click();
  const projectGrant = page.getByRole('dialog', { name: 'Grant access', exact: true });
  await projectGrant.getByRole('combobox', { name: 'Recipient type', exact: true }).click();
  await page.getByRole('option', { name: 'Group', exact: true }).click();
  await projectGrant.getByRole('combobox', { name: 'Recipient', exact: true }).click();
  await expect(page.getByRole('option')).toHaveText(['Design']);
  await page.getByRole('option', { name: 'Design', exact: true }).click();
  await projectGrant.getByRole('combobox', { name: 'Access level', exact: true }).click();
  await page.getByRole('option', { name: 'Read + write', exact: true }).click();
  await projectGrant.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Design reviews billing');
  await projectGrant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(projectGrant).toBeHidden();
  await expect(projectAccess.getByRole('row', { name: /Design/ })).toContainText('Read + write');
  await projectDrawer.getByRole('button', { name: 'Remove access of Camille Roy', exact: true }).click();
  const projectRemove = page.getByRole('alertdialog', { name: 'Remove this access?', exact: true });
  await projectRemove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(projectRemove).toBeHidden();
  await expect(projectAccess.getByRole('row', { name: /Camille Roy/ })).toHaveCount(0);

  expect(state.posts.every(post => uuid.test(post.parent_request_id))).toBe(true);
  expect(sent()).toEqual([
    { route: 'grants', request: { recipient_kind: 'user', recipient_id: id(33), purpose: 'Weekly billing review',
      resource: { resource_kind: 'space', resource_id: 'billing-api', actions: ['read'] }, space_incarnation: created } },
    { route: 'reductions', request: { tag: 'grant_remove', grant_kind: 'resource', grant_id: id(603),
      expected: { recipient_kind: 'agent', recipient_id: id(501), resource_kind: 'space', resource_id: 'billing-api', actions: ['read', 'write'] } } },
    { route: 'space-settings', request: { space_id: 'billing-api', space_created_at: created,
      expected: { mid_file_threshold_bytes: null }, changes: { mid_file_threshold_bytes: 8192 } } },
    { route: 'space-settings', request: { space_id: 'billing-api', space_created_at: created,
      expected: { mid_file_threshold_bytes: null }, changes: { mid_file_threshold_bytes: 32768 } } },
    { route: 'space-settings', request: { space_id: 'billing-api', space_created_at: created,
      expected: { mid_archive_enabled: null }, changes: { mid_archive_enabled: false } } },
    { route: 'space-settings', request: { space_id: 'billing-api', space_created_at: created,
      expected: { automatic_consolidation: { override: null } }, changes: { automatic_consolidation: 'stop' } } },
    { route: 'reductions', request: { tag: 'space_project_rebind', space_id: 'billing-api', expected_binding_id: 'billing-api-binding', new_project_id: DESIGN, space_incarnation: created } },
    { route: 'reductions', request: { tag: 'space_project_rebind', space_id: 'billing-api', expected_binding_id: 'billing-api-binding-7', new_project_id: null, space_incarnation: created } },
    { route: 'reductions', request: { tag: 'space_project_rebind', space_id: 'billing-api', expected_binding_id: null, new_project_id: id(403), space_incarnation: created } },
    { route: 'projects', request: { display_name: 'Archive', purpose: 'Retired billing data' } },
    { route: 'grants', request: { recipient_kind: 'group', recipient_id: id(302), purpose: 'Design reviews billing',
      resource: { resource_kind: 'project', resource_id: BILLING, actions: ['read', 'write'] } } },
    { route: 'reductions', request: { tag: 'grant_remove', grant_kind: 'resource', grant_id: id(611),
      expected: { recipient_kind: 'user', recipient_id: id(31), resource_kind: 'project', resource_id: BILLING, actions: ['manage', 'read', 'write'] } } },
  ]);
});

// #2347: the refusal of a confirmation whose shown state changed; the refresh sentence only once the refresh succeeded.
const CHANGED = /This space or access changed since the confirmation opened, or you can no longer change it\. Nothing was changed\./;
const REFRESHED = /changed since the confirmation opened, or you can no longer change it\. Nothing was changed\. The screen was refreshed: open the action again to act on the current state\./;

// #2195 review R1-F1: a dialog sends what it showed when it opened. A refusal re-reads the screen, but nothing is sent again
// with the refreshed state unless the action is opened again: a refused confirmation (an AlertDialog since R1-F2) closes,
// with the refusal in the drawer and focus on the control that opened it, and only a new opening takes the replacement
// consent or the moved binding; a refused form stays open and still sends the value it opened with.
test('#2195 a refused dialog never sends refreshed preconditions; a refused confirmation closes and must be opened again', async ({ page }) => {
  const state = await openMemoryOperations(page, {});
  const billing = () => state.data.spaces.find(row => row.space_id === 'billing-api');
  const sent = filter => state.posts.map(post => post.request).filter(filter);
  state.answer = body => {
    const request = body.request;
    if (body.route === 'space-settings' && 'automatic_consolidation' in request.changes
        && request.expected.automatic_consolidation.override === null) {
      // A manager set an override since the drawer was read: still enabled, at another threshold (#3721).
      billing().settings.automatic_consolidation = { ...billing().settings.automatic_consolidation, source: 'space', threshold: 30, override: 30 };
      return { status: 503, error: 'control_conflict' };
    }
    if (body.route === 'space-settings' && 'mid_file_threshold_bytes' in request.changes) {
      billing().settings.mid_file_threshold_bytes = 4096;
      return { status: 503, error: 'control_conflict' };
    }
    if (body.route === 'reductions' && request.tag === 'space_project_rebind' && request.expected_binding_id === 'billing-api-binding') {
      // Someone moved the space meanwhile: its binding is a new one, and the server refuses the stale one.
      billing().binding_id = 'billing-api-binding-moved';
      return { status: 403, error: 'control_authority' };
    }
    return null;
  };
  await spaceRow(page, 'billing-api').click();
  const drawer = spaceDrawer(page, 'billing-api');
  await drawer.getByRole('tab', { name: 'Settings', exact: true }).click();
  // Stop: refused as a conflict. The confirmation closes (it cannot be sent again as it was); the drawer says why.
  const stopButton = drawer.getByRole('button', { name: 'Stop…', exact: true });
  await stopButton.click();
  const stop = page.getByRole('alertdialog', { name: 'Stop automatic consolidation?', exact: true });
  await expect(stop.getByRole('checkbox')).toHaveCount(0);
  await stop.getByRole('button', { name: 'Stop automatic consolidation', exact: true }).click();
  await expect(stop).toBeHidden();
  await expect(drawer.getByText(/open the action again to act on the current value/)).toBeVisible();
  await expect(stopButton).toBeFocused();
  await expect.poll(() => state.reads.length).toBeGreaterThan(1);
  expect(sent(request => 'automatic_consolidation' in (request.changes || {}))).toHaveLength(1);
  // Opened again, it takes the current (replacement) override, and goes through.
  await stopButton.click();
  await stop.getByRole('button', { name: 'Stop automatic consolidation', exact: true }).click();
  await expect(stop).toBeHidden();
  await expect(drawer.getByRole('tabpanel', { name: 'Settings', exact: true })).toContainText('Automatic consolidationOff');
  // The threshold form: refused, it stays open and still sends the value it opened with, never the refreshed one.
  await drawer.getByRole('button', { name: 'Change…', exact: true }).click();
  const threshold = page.getByRole('dialog', { name: 'MID compaction threshold', exact: true });
  await threshold.getByRole('combobox', { name: 'Threshold', exact: true }).click();
  await page.getByRole('option', { name: 'A value for this space', exact: true }).click();
  await threshold.getByRole('spinbutton', { name: 'Threshold in KB', exact: true }).fill('32');
  await threshold.getByRole('button', { name: 'Save threshold', exact: true }).click();
  await expect(threshold.getByText(/open the action again to act on the current value/)).toBeVisible();
  // The screen was read again (the dialog states the current value), yet the retry below keeps the value it opened with.
  await expect(threshold).toContainText('Current: 4 KB · this space');
  await threshold.getByRole('button', { name: 'Save threshold', exact: true }).click();
  await expect.poll(() => sent(request => 'mid_file_threshold_bytes' in (request.changes || {})).length).toBe(2);
  await threshold.getByRole('button', { name: 'Cancel', exact: true }).click();
  // The project change: refused because the binding moved; it closes; opened again, it names the current binding.
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  const projectButton = drawer.getByRole('button', { name: 'Change project…', exact: true });
  const review = async () => {
    await projectButton.click();
    const form = page.getByRole('dialog', { name: 'Change project', exact: true });
    await form.getByRole('combobox', { name: 'Project', exact: true }).click();
    await page.getByRole('option', { name: 'Design system', exact: true }).click();
    await form.getByRole('button', { name: 'Review change', exact: true }).click();
    const rebind = page.getByRole('alertdialog', { name: 'Change the project of this space?', exact: true });
    await rebind.getByRole('button', { name: 'Move to project', exact: true }).click();
    await expect(rebind).toBeHidden();
  };
  await review();
  await expect(drawer.getByText(REFRESHED)).toBeVisible();
  await expect(projectButton).toBeFocused();
  expect(sent(request => request.tag === 'space_project_rebind')).toHaveLength(1);
  await review();
  await expect(drawer).toContainText('Project Design system');
  expect(sent(request => 'automatic_consolidation' in (request.changes || {})).map(request => request.expected))
    .toEqual([{ automatic_consolidation: { override: null } }, { automatic_consolidation: { override: 30 } }]);
  expect(sent(request => 'mid_file_threshold_bytes' in (request.changes || {})).map(request => request.expected))
    .toEqual([{ mid_file_threshold_bytes: null }, { mid_file_threshold_bytes: null }]);
  expect(sent(request => request.tag === 'space_project_rebind').map(request => request.expected_binding_id))
    .toEqual(['billing-api-binding', 'billing-api-binding-moved']);
});

// #2195 review round 2 (R1-F1 sibling): a grant form binds the grant to the space it opened on. If that space is retired and
// recreated under the same ID while the form is open, the grant is refused instead of landing on the replacement, for a
// user, a group and another user's agent (admitted with its incarnation by the store since #2294), and retrying the same open form still names the opening incarnation; only a new opening
// takes the replacement.
test('#2195 a grant form opened on a space never grants on a space recreated under the same ID', async ({ page }) => {
  const state = await openMemoryOperations(page, {});
  const opening = operations().spaces[0].created_at;
  const recreated = '2026-11-10T21:00:00.000000Z';
  const grants = () => state.posts.filter(post => post.route === 'grants').map(post => post.request);
  await spaceRow(page, 'billing-api').click();
  const drawer = spaceDrawer(page, 'billing-api');
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  await drawer.getByRole('button', { name: 'Grant access…', exact: true }).click();
  const grant = page.getByRole('dialog', { name: 'Grant access', exact: true });
  // While the form is open, the space is retired and recreated under the same ID: a new incarnation, no access yet.
  const billing = state.data.spaces.find(row => row.space_id === 'billing-api');
  Object.assign(billing, { created_at: recreated, accesses: [] });
  const pick = async (field, option) => { await grant.getByRole('combobox', { name: field, exact: true }).click(); await page.getByRole('option', { name: option, exact: true }).click(); };
  await pick('Recipient type', 'User');
  await pick('Recipient', 'Sara Ndiaye');
  await grant.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Weekly billing review');
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  // Refused, in the form; the screen is read again (the replacement now has no direct access).
  await expect(grant.getByText(/does not authorize this action/)).toBeVisible();
  await expect.poll(() => state.reads.length).toBeGreaterThan(1);
  // Retried as it is, the open form still names the space it opened on.
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect.poll(() => grants().length).toBe(2);
  await pick('Recipient type', 'Group');
  await pick('Recipient', 'Design');
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect.poll(() => grants().length).toBe(3);
  // An agent owned by another user (codex-billing is Camille Roy's; the operator is owner@example.org).
  await pick('Recipient type', 'Agent');
  await pick('Recipient', 'codex-billing');
  await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect.poll(() => grants().length).toBe(4);
  await expect(grant).toBeVisible();
  await grant.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(grant).toBeHidden();
  expect(billing.accesses).toEqual([]);
  // Opened again, the form takes the replacement's incarnation, and the grants go through.
  for (const [kind, recipient, purpose] of [['Group', 'Design', 'Design reviews the new space'], ['Agent', 'codex-billing', 'Billing agent on the new space']]) {
    await drawer.getByRole('button', { name: 'Grant access…', exact: true }).click();
    await pick('Recipient type', kind);
    await pick('Recipient', recipient);
    await grant.getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill(purpose);
    await grant.getByRole('button', { name: 'Grant access', exact: true }).click();
    await expect(grant).toBeHidden();
  }
  expect(grants().map(request => [request.recipient_kind, request.space_incarnation]))
    .toEqual([['user', opening], ['user', opening], ['group', opening], ['agent', opening], ['group', recreated], ['agent', recreated]]);
  expect(billing.accesses.map(row => row.recipient_id)).toEqual([id(302), id(501)]);
});

// #2347 (#2195 review round 3, server rules of #2301): a confirmation names what it showed. Attaching an unassigned space
// names the space's incarnation, so a space retired and recreated under the same ID meanwhile is not attached; removing a
// grant names its recipient, resource and actions, so a read grant revoked and regranted as manage meanwhile (the store
// reuses its grant ID) is not removed. Each refusal says the state changed, closes the confirmation and refreshes the
// screen; nothing is sent again until the action is opened again, and that new opening acts on the current state.
test('#2347 a confirmation never attaches a recreated space nor removes a regranted access', async ({ page }) => {
  const state = await openMemoryOperations(page, {});
  const space = name => state.data.spaces.find(row => row.space_id === name);
  const posts = tag => state.posts.map(post => post.request).filter(request => request.tag === tag);
  // Attach from an unassigned space; the space is recreated while the confirmation is open.
  await spaceRow(page, 'research-notes').click();
  let drawer = spaceDrawer(page, 'research-notes');
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  const attach = async () => {
    await drawer.getByRole('button', { name: 'Attach to a project…', exact: true }).click();
    const form = page.getByRole('dialog', { name: 'Attach to a project', exact: true });
    await form.getByRole('combobox', { name: 'Project', exact: true }).click();
    await page.getByRole('option', { name: 'Research', exact: true }).click();
    await form.getByRole('button', { name: 'Review change', exact: true }).click();
    return page.getByRole('alertdialog', { name: 'Change the project of this space?', exact: true });
  };
  let confirmation = await attach();
  const opening = space('research-notes').created_at;
  const recreated = '2026-11-11T08:00:00.000000Z';
  Object.assign(space('research-notes'), { created_at: recreated, accesses: [], binding_id: null, project_id: null });
  await confirmation.getByRole('button', { name: 'Attach to project', exact: true }).click();
  await expect(confirmation).toBeHidden();
  await expect(drawer.getByText(REFRESHED)).toBeVisible();
  expect(space('research-notes').project_id).toBe(null);
  confirmation = await attach();
  await confirmation.getByRole('button', { name: 'Attach to project', exact: true }).click();
  await expect(confirmation).toBeHidden();
  await expect(drawer).toContainText('Project Research');
  expect(posts('space_project_rebind').map(request => request.space_incarnation)).toEqual([opening, recreated]);
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();
  // A read grant on a space, revoked and regranted as manage under the same grant ID while its removal is open.
  await spaceRow(page, 'tax-engine').click();
  drawer = spaceDrawer(page, 'tax-engine');
  await drawer.getByRole('tab', { name: 'Access', exact: true }).click();
  const ines = () => space('tax-engine').accesses.find(row => row.grant_id === id(606));
  await drawer.getByRole('button', { name: 'Remove access of Inès Bernard', exact: true }).click();
  let remove = page.getByRole('alertdialog', { name: 'Remove this access?', exact: true });
  ines().actions = ['manage', 'read', 'write'];
  await remove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(remove).toBeHidden();
  await expect(drawer.getByText(REFRESHED)).toBeVisible();
  expect(ines().actions).toEqual(['manage', 'read', 'write']);
  await expect(drawer.getByRole('row', { name: /Inès Bernard/ })).toContainText('Manage');
  // Opened again, the removal names the current level and goes through.
  await drawer.getByRole('button', { name: 'Remove access of Inès Bernard', exact: true }).click();
  await remove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(remove).toBeHidden();
  await expect(drawer.getByRole('row', { name: /Inès Bernard/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();
  // The same on a project: the Billing team's read access to Billing platform, regranted as manage meanwhile.
  await spacesTable(page).getByRole('row', { name: 'Billing platform, open project', exact: true }).click();
  drawer = spaceDrawer(page, 'Billing platform');
  const project = state.data.projects.find(row => row.name === 'Billing platform');
  const team = () => project.accesses.find(row => row.grant_id === id(610));
  await drawer.getByRole('button', { name: 'Remove access of Billing team', exact: true }).click();
  remove = page.getByRole('alertdialog', { name: 'Remove this access?', exact: true });
  team().actions = ['manage', 'read', 'write'];
  // This time the operator read that the refusal starts fails: the banner says what happened and never claims a refresh.
  state.failStatus = 503;
  const reads = state.reads.length;
  await remove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(remove).toBeHidden();
  await expect(drawer.getByText(CHANGED)).toBeVisible();
  await expect.poll(() => state.reads.length).toBeGreaterThan(reads);
  await expect(page.getByText('The list below is the last one read.')).toBeAttached();
  await expect(drawer.getByText(CHANGED)).not.toContainText('The screen was refreshed');
  expect(team().actions).toEqual(['manage', 'read', 'write']);
  // The list is read again from the screen; the drawer then shows the current grant.
  delete state.failStatus;
  await page.keyboard.press('Escape');
  await expect(drawer).toBeHidden();
  await page.getByRole('region', { name: 'Memory Operations' }).getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText('The list below is the last one read.')).toHaveCount(0);
  await spacesTable(page).getByRole('row', { name: 'Billing platform, open project', exact: true }).click();
  await drawer.getByRole('button', { name: 'Remove access of Billing team', exact: true }).click();
  await remove.getByRole('button', { name: 'Remove access', exact: true }).click();
  await expect(remove).toBeHidden();
  expect(team()).toBeUndefined();
  expect(posts('grant_remove').map(request => [request.grant_id, request.expected.resource_kind, request.expected.actions]))
    .toEqual([[id(606), 'space', ['read']], [id(606), 'space', ['manage', 'read', 'write']],
      [id(610), 'project', ['read']], [id(610), 'project', ['manage', 'read', 'write']]]);
});

// #2195, gate steps 3.1 and 3.2: the space drawer and every dialog over it stay mounted and are driven by `open`, so the
// DS transition plays on opening and on every closing path, with their content kept until they leave; after each completed
// action, focus lands on a visible target inside the drawer. The same sampler as #2191, with reduced motion off and on.
for (const reducedMotion of ['no-preference', 'reduce']) test(`#2195 the space drawer and its dialogs keep the DS transitions and place focus after each action (${reducedMotion})`, async ({ page }) => {
  test.setTimeout(playwrightTimeout(240_000));
  await page.emulateMedia({ reducedMotion });
  await page.setViewportSize(views[0]);
  const state = await openMemoryOperations(page);
  await watchOverlays(page);
  const DRAWER = '[data-slot="drawer-popup"]';
  const ALERT = '[data-slot="alert-dialog-popup"]';
  const DIALOG = '[data-slot="dialog-popup"]';
  const press = async (locator, key = 'Enter') => { await locator.focus(); await page.keyboard.press(key); };
  const measured = [];
  const focusLandings = [];
  const expected = { mounts: [], endings: [] };
  const cycle = async (overlay, slot, closingPath, title, open, close) => {
    const selector = { drawer: DRAWER, dialog: DIALOG, alert: ALERT }[slot];
    const opening = summarize(await sample(page, selector, open), 'open');
    await page.waitForTimeout(80);
    const closing = summarize(await sample(page, selector, close), 'close');
    await expect(page.locator(selector)).toHaveCount(0);
    measured.push({ overlay, path: closingPath, open: opening, close: closing });
    expected.mounts.push({ slot, starting: true });
    expected.endings.push([slot, true, title, true]);
  };
  const row = name => spaceRow(page, name);
  const drawerPaths = [['Escape', () => page.keyboard.press('Escape')],
    ['close button', () => press(spaceDrawer(page, 'tax-engine').getByRole('button', { name: 'Close space drawer', exact: true }))],
    ['footer Close', () => press(spaceDrawer(page, 'tax-engine').getByRole('button', { name: 'Close', exact: true }))],
    ['backdrop', () => page.mouse.click(300, 450)]];
  for (const [closingPath, close] of drawerPaths) {
    await cycle('Space drawer', 'drawer', closingPath, 'tax-engine', async () => {
      await press(row('tax-engine'));
      await expect(spaceDrawer(page, 'tax-engine')).toBeVisible();
    }, close);
    if (closingPath !== 'backdrop') {
      await expect(row('tax-engine')).toBeFocused();
      focusLandings.push({ action: `Close the space drawer (${closingPath})`, focus: await describeFocus(page) });
    }
  }
  const dialog = name => page.getByRole('dialog', { name, exact: true });
  const dialogPaths = (name, submit) => [['Cancel', () => press(dialog(name).getByRole('button', { name: 'Cancel', exact: true }))],
    ['Escape', () => page.keyboard.press('Escape')],
    ['close button', () => press(dialog(name).getByRole('button', { name: 'Close', exact: true }))],
    ['backdrop', () => page.mouse.click(5, 5)], ['completion', submit]];
  const dialogCycles = async (name, trigger, prepare, submit, completionFocus) => {
    for (const [closingPath, close] of dialogPaths(name, submit)) {
      await cycle(name, 'dialog', closingPath, name, async () => {
        await trigger();
        await expect(dialog(name)).toBeVisible();
        await prepare(closingPath === 'completion');
      }, close);
      if (closingPath === 'completion') {
        await expect(completionFocus()).toBeFocused();
        focusLandings.push({ action: `${name}: completed`, focus: await describeFocus(page) });
      }
    }
  };
  // A confirmation is an AlertDialog (R1-F2): no close button and no backdrop close; Cancel, Escape or its verb button.
  const alert = name => page.getByRole('alertdialog', { name, exact: true });
  const alertCycles = async (name, trigger, verb, completionFocus) => {
    for (const [closingPath, close] of [['Cancel', () => press(alert(name).getByRole('button', { name: 'Cancel', exact: true }))],
      ['Escape', () => page.keyboard.press('Escape')], ['completion', () => press(alert(name).getByRole('button', { name: verb, exact: true }))]]) {
      await cycle(name, 'alert', closingPath, name, async () => {
        await trigger();
        await expect(alert(name)).toBeVisible();
      }, close);
      if (closingPath === 'completion') {
        await expect(completionFocus()).toBeFocused();
        focusLandings.push({ action: `${name}: completed`, focus: await describeFocus(page) });
      }
    }
  };
  const choose = async (field, option) => { await press(dialog(field[0]).getByRole('combobox', { name: field[1], exact: true })); await page.getByRole('option', { name: option, exact: true }).click(); };
  await press(row('billing-api'));
  const drawer = spaceDrawer(page, 'billing-api');
  await expect(drawer).toBeVisible();
  expected.mounts.push({ slot: 'drawer', starting: true });
  const tab = name => drawer.getByRole('tab', { name, exact: true });
  const button = name => drawer.getByRole('button', { name, exact: true });
  // Access: Grant access (a form), then Remove access (its completion removes the row and its button).
  await press(tab('Access'));
  await dialogCycles('Grant access', () => press(button('Grant access…')), async complete => {
    if (!complete) return;
    await choose(['Grant access', 'Recipient type'], 'User');
    await choose(['Grant access', 'Recipient'], 'Sara Ndiaye');
    await dialog('Grant access').getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Weekly billing review');
  }, () => press(dialog('Grant access').getByRole('button', { name: 'Grant access', exact: true })), () => button('Grant access…'));
  await expect(drawer.getByRole('row', { name: /Sara Ndiaye/ })).toBeVisible();
  await alertCycles('Remove this access?', () => press(button('Remove access of codex-billing')), 'Remove access', () => button('Grant access…'));
  await expect(drawer.getByRole('row', { name: /codex-billing/ })).toHaveCount(0);
  // Settings: the threshold (a form), the archive (its button changes) and Stop (its button goes).
  await press(tab('Settings'));
  await dialogCycles('MID compaction threshold', () => press(button('Change…')), async complete => {
    if (!complete) return;
    await choose(['MID compaction threshold', 'Threshold'], 'A value for this space');
    await dialog('MID compaction threshold').getByRole('spinbutton', { name: 'Threshold in KB', exact: true }).fill('32');
  }, () => press(dialog('MID compaction threshold').getByRole('button', { name: 'Save threshold', exact: true })), () => button('Change…'));
  await alertCycles('Turn off the MID to LONG archive?', () => press(button('Turn off for this space…')), 'Turn off archive', () => button('Use instance default…'));
  await alertCycles('Stop automatic consolidation?', () => press(button('Stop…')), 'Stop automatic consolidation', () => tab('Settings'));
  await expect(button('Stop…')).toHaveCount(0);
  // Access: the project of the space, chosen in a form, then confirmed in a second dialog opened from its Review change.
  await press(tab('Access'));
  for (const [closingPath, close] of dialogPaths('Change project', null).slice(0, 4)) {
    await cycle('Change project', 'dialog', closingPath, 'Change project', async () => {
      await press(button('Change project…'));
      await expect(dialog('Change project')).toBeVisible();
    }, close);
  }
  const reviewChange = async () => {
    await press(button('Change project…'));
    await expect(dialog('Change project')).toBeVisible();
    await choose(['Change project', 'Project'], 'Design system');
    await press(dialog('Change project').getByRole('button', { name: 'Review change', exact: true }));
    await expect(alert('Change the project of this space?')).toBeVisible();
    // The form leaves (closing path: completion, Review change) as its confirmation comes in.
    expected.mounts.push({ slot: 'dialog', starting: true });
    expected.endings.push(['dialog', true, 'Change project', true]);
  };
  await alertCycles('Change the project of this space?', reviewChange, 'Move to project', () => button('Change project…'));
  await expect(drawer).toContainText('Project Design system');
  await page.keyboard.press('Escape');
  await expect(page.locator(DRAWER)).toHaveCount(0);
  expected.endings.push(['drawer', true, 'billing-api', true]);
  await expect(row('billing-api')).toBeFocused();
  focusLandings.push({ action: 'Close the space drawer after the actions (Escape)', focus: await describeFocus(page) });
  // The project drawer (derived from the group drawer): every closing path, then Grant access and Remove access in it.
  const projectRow = name => spacesTable(page).getByRole('row', { name: `${name}, open project`, exact: true });
  for (const [closingPath, close] of [['Escape', () => page.keyboard.press('Escape')],
    ['close button', () => press(spaceDrawer(page, 'Design system').getByRole('button', { name: 'Close project drawer', exact: true }))],
    ['footer Close', () => press(spaceDrawer(page, 'Design system').getByRole('button', { name: 'Close', exact: true }))],
    ['backdrop', () => page.mouse.click(300, 450)]]) {
    await cycle('Project drawer', 'drawer', closingPath, 'Design system', async () => {
      await press(projectRow('Design system'));
      await expect(spaceDrawer(page, 'Design system')).toBeVisible();
    }, close);
    if (closingPath !== 'backdrop') {
      await expect(projectRow('Design system')).toBeFocused();
      focusLandings.push({ action: `Close the project drawer (${closingPath})`, focus: await describeFocus(page) });
    }
  }
  await press(projectRow('Design system'));
  const projectDrawer = spaceDrawer(page, 'Design system');
  await expect(projectDrawer).toBeVisible();
  expected.mounts.push({ slot: 'drawer', starting: true });
  const projectButton = name => projectDrawer.getByRole('button', { name, exact: true });
  await dialogCycles('Grant access', () => press(projectButton('Grant access…')), async complete => {
    if (!complete) return;
    await choose(['Grant access', 'Recipient type'], 'Group');
    await choose(['Grant access', 'Recipient'], 'Billing team');
    await dialog('Grant access').getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Billing reads the design tokens');
  }, () => press(dialog('Grant access').getByRole('button', { name: 'Grant access', exact: true })), () => projectButton('Grant access…'));
  await expect(projectDrawer.getByRole('row', { name: /Billing team/ })).toBeVisible();
  await alertCycles('Remove this access?', () => press(projectButton('Remove access of Billing team')), 'Remove access', () => projectButton('Grant access…'));
  await expect(projectDrawer.getByRole('row', { name: /Billing team/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.locator(DRAWER)).toHaveCount(0);
  expected.endings.push(['drawer', true, 'Design system', true]);
  // Create project…, a form over the screen: every closing path; its completion leaves focus on its button.
  const createButton = page.getByRole('button', { name: 'Create project…', exact: true });
  await dialogCycles('Create project', () => press(createButton), async complete => {
    if (!complete) return;
    await dialog('Create project').getByRole('textbox', { name: 'Project name', exact: true }).fill('Archive');
    await dialog('Create project').getByRole('textbox', { name: 'Purpose (recorded in the audit)', exact: true }).fill('Retired billing data');
  }, () => press(dialog('Create project').getByRole('button', { name: 'Create project', exact: true })), () => createButton);
  await expect(projectRow('Archive')).toBeVisible();
  // A refresh that no longer lists the open space (retired meanwhile) takes its row with it: the drawer slides out with
  // what it showed, and focus goes to the list, which stays.
  await press(row('ds-storybook'));
  const retired = spaceDrawer(page, 'ds-storybook');
  await expect(retired).toBeVisible();
  expected.mounts.push({ slot: 'drawer', starting: true }, { slot: 'alert', starting: true });
  state.answer = () => { state.data.spaces = state.data.spaces.filter(item => item.space_id !== 'ds-storybook'); return null; };
  await press(retired.getByRole('tab', { name: 'Access', exact: true }));
  await press(retired.getByRole('button', { name: 'Remove access of Design', exact: true }));
  await press(alert('Remove this access?').getByRole('button', { name: 'Remove access', exact: true }));
  await expect(page.locator(DRAWER)).toHaveCount(0);
  await expect(row('ds-storybook')).toHaveCount(0);
  await expect(page.getByRole('group', { name: 'Spaces list', exact: true })).toBeFocused();
  expected.endings.push(['alert', true, 'Remove this access?', true], ['drawer', true, 'ds-storybook', true]);
  focusLandings.push({ action: 'The open space leaves the list (refresh after Remove access)', focus: await describeFocus(page) });
  // Every popup was added with the DS starting style (none mounted already open) and kept, with its title and content,
  // while it carried the ending style (none unmounted on close), then removed.
  const overlays = await page.evaluate(() => window.__overlays);
  const order = endings => endings.map(({ slot, attached, title, content }) => [slot, attached, title, content]);
  expect(overlays.mounts.every(mount => mount.starting)).toBe(true);
  expect(overlays.mounts).toHaveLength(expected.mounts.length);
  expect(order(overlays.endings).sort()).toEqual([...expected.endings].sort());
  expect(focusLandings.every(landing => /^(drawer: |page: tr |page: div "Spaces list"|page: button "Create project…")/.test(landing.focus))).toBe(true);
  fs.mkdirSync(EVIDENCE, { recursive: true });
  fs.writeFileSync(path.join(EVIDENCE, `memory-operations-overlay-motion-${reducedMotion}.json`), `${JSON.stringify({ measured, focusLandings }, null, 2)}\n`);
});

// #3721: the opened space's automatic consolidation state is read with its setup, as the space page reads it, at each
// opening; a failed read says so. Dashboard reference gate for the changed Settings rows, three widths, light and dark.
for (const view of views.slice(0, 3)) for (const theme of ['light', 'dark']) {
  test(`3721 Memory Operations automatic state at ${view.width}x${view.height} ${theme}`, async ({ page }, info) => {
    const data = operations();
    const row = name => data.spaces.find(space => space.space_id === name);
    row('billing-api').settings.automatic_consolidation = { source: 'instance', threshold: 20, override: null,
      state: 'blocked', reason: 'automatic_run_needs_attention' };
    row('ds-storybook').settings.automatic_consolidation = { source: 'instance', threshold: 20, override: null,
      state: 'unavailable', reason: 'automatic_state_unavailable' };
    await harness(page, theme, { session: tenantOperator(), access: operatorAccess() });
    const state = { data };
    await serveMemoryOperations(page, state);
    await page.setViewportSize(view);
    await page.goto(`${ORIGIN}/#/operator/memory`);
    await inShell(page);
    await expect(page.locator('html')).toHaveAttribute('data-hm-theme', theme);
    const proof = process.env.HIVEMIND_QA3721_DIR;
    if (proof) fs.mkdirSync(proof, { recursive: true });
    for (const [name, text, label] of [['billing-api', 'Needs attention', 'blocked'], ['ds-storybook', 'State unavailable', 'unavailable']]) {
      await spaceRow(page, name).click();
      const drawer = spaceDrawer(page, name);
      await drawer.getByRole('tab', { name: 'Settings', exact: true }).click();
      const settings = drawer.locator('[data-panel="settings"]');
      await expect(settings).toContainText(`Automatic consolidationOn · after 20 notes · instance default ${text}`);
      await noHorizontalScroll(page);
      const shot = `3721-memops-${label}-${view.width}-${theme}`;
      await settings.screenshot({ path: proof ? path.join(proof, `${shot}.png`) : info.outputPath(`${shot}.png`) });
      await compareDashboardDesignSystem(page, shot, null, { scope: '[data-panel="settings"] .hm-coss', minimum: 2, outputDir: proof });
      await page.keyboard.press('Escape');
      await expect(drawer).toHaveCount(0);
    }
    // The list itself reads no state; each opening reads its space again, nothing kept.
    await spaceRow(page, 'billing-api').click();
    await expect(spaceDrawer(page, 'billing-api')).toBeVisible();
    await expect.poll(() => state.setupReads).toEqual(['billing-api', 'ds-storybook', 'billing-api']);
  });
}
