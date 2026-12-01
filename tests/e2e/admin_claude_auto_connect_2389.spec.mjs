import { expect, test } from '@playwright/test';
import { writeFile } from 'node:fs/promises';
import { ORIGIN } from './fixtures/portal-634.mjs';
import { access, harness, id, navLink, noHorizontalScroll, operator, session, views } from './fixtures/single-login-1593.mjs';
import { compareDashboardDesignSystem } from './fixtures/dashboard-design-system.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { sampleMotion, summarizeClose, summarizeOpen } from './fixtures/user-drawer.mjs';

const TENANT = id(3);
const ISSUER = 'https://identity.anthropic.com/issuers/example';
const SETTINGS_ROUTE = '#/identity/claude-auto-connect';
const OLD_ROUTE = '#/account/claude-auto-connect';
const operatorForTenant = () => ({ ...operator(), tenant_admin: true, tenant_id: TENANT, tenant_name: 'Research' });
const API = `${ORIGIN}/api/auth17/browser/claude-auto-connect`;

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`deployment operator configures Claude Auto-connect at ${viewport.width} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(viewport);
    await harness(page, theme, { session: operatorForTenant(), access: access(true) });
    let trust = { tenant_id: TENANT, issuer: null, revision: 0 };
    const posted = [];
    let refuseNext = false;
    await page.route(API, route => {
      if (route.request().method() === 'GET') return route.fulfill({ json: trust });
      const value = route.request().postDataJSON();
      if (refuseNext) {
        refuseNext = false;
        return route.fulfill({ status: 409, json: { error: 'control_conflict' } });
      }
      posted.push(value);
      if (value.expected_revision !== trust.revision) return route.fulfill({ status: 409, json: { error: 'control_conflict' } });
      trust = { tenant_id: value.tenant_id, issuer: value.issuer, revision: trust.revision + 1 };
      return route.fulfill({ json: trust });
    });
    const agentRequests = [];
    await page.route(API + '/agents', route => {
      agentRequests.push(route.request().method());
      return route.fulfill({ status: 404 });
    });
    await page.goto(`${ORIGIN}/#/account`);
    await expect(page.getByRole('tab', { name: 'Personal space' })).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Claude Auto-connect' })).toHaveCount(0);
    const identityLink = viewport.width < 1024 ? await navLink(page, 'Identity & Groups')
      : page.locator('#sidebarNavOperator').getByRole('link', { name: 'Identity & Groups', exact: true });
    await identityLink.click();
    await page.getByRole('tab', { name: 'Claude Auto-connect' }).click();
    await expect(page).toHaveURL(ORIGIN + '/' + SETTINGS_ROUTE);
    const settings = page.getByRole('group', { name: 'Claude Auto-connect settings' });
    await expect(settings.getByText('Disabled', { exact: true })).toBeVisible();
    await expect(settings.getByRole('button', { name: 'Copy tenant ID' })).toBeVisible();
    await settings.getByRole('textbox', { name: 'Claude issuer URL' }).fill(ISSUER);
    await settings.getByRole('button', { name: 'Save issuer' }).click();
    await expect(settings.getByText('Enabled', { exact: true })).toBeVisible();
    await expect(settings).toBeFocused();
    await expect(settings.getByText('dedicated claude-auto-connect agent', { exact: false })).toBeVisible();
    await expect(settings.getByRole('combobox')).toHaveCount(0);
    expect(agentRequests).toEqual([]);
    expect(posted).toEqual([{ tenant_id: TENANT, issuer: ISSUER, expected_revision: 0 }]);
    await noHorizontalScroll(page);
    expect(await smallTouchTargets(page, '.hm-claude-settings :is(button,[data-slot="input-control"],[role="combobox"])')).toEqual([]);
    await compareDashboardDesignSystem(page, `Claude Auto-connect ${viewport.width} ${theme}`, null, {
      scope: '[aria-label="Claude Auto-connect settings"] *', minimum: 10, screen: 'claude-auto-connect',
      // The 1.7 comparator keeps Account's reviewed shell composition opt-in.
      extraStyles: ['configuration.css', 'identity.css'],
    });
    await page.screenshot({ path: info.outputPath('enabled.png'), fullPage: true });
    await settings.getByRole('button', { name: 'Disable Auto-connect…' }).click();
    const dialog = page.getByRole('alertdialog');
    await expect(dialog.getByRole('heading')).toHaveText('Disable Claude Auto-connect?');
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    expect(posted).toHaveLength(1);
    await settings.getByRole('button', { name: 'Disable Auto-connect…' }).click();
    await dialog.getByRole('button', { name: 'Disable Auto-connect' }).click();
    await expect(settings.getByText('Disabled', { exact: true })).toBeVisible();
    await expect(settings).toBeFocused();
    expect(posted[1]).toEqual({ tenant_id: TENANT, issuer: null, expected_revision: 1 });
    refuseNext = true;
    await settings.getByRole('textbox', { name: 'Claude issuer URL' }).fill(ISSUER);
    await settings.getByRole('button', { name: 'Save issuer' }).click();
    await expect(settings.getByText('These settings changed.', { exact: false })).toBeVisible();
    await expect(settings.getByText('Disabled', { exact: true })).toBeVisible();

    if (viewport.width === 1440 && theme === 'light' && process.env.HIVEMIND_STORYBOOK_ORIGIN) {
      const reference = await page.context().newPage();
      const base = process.env.HIVEMIND_STORYBOOK_ORIGIN;
      const popup = '[data-slot="alert-dialog-popup"]';
      const trigger = settings.getByRole('button', { name: 'Disable Auto-connect…' });
      await settings.getByRole('textbox', { name: 'Claude issuer URL' }).fill(ISSUER);
      await settings.getByRole('button', { name: 'Save issuer' }).click();
      await expect(trigger).toBeVisible();
      for (const reducedMotion of ['no-preference', 'reduce']) {
        await page.emulateMedia({ reducedMotion });
        await reference.emulateMedia({ reducedMotion });
        await reference.goto(`${base}/iframe.html?id=components-alertdialog--controlled&viewMode=story`);
        const referenceTrigger = reference.getByRole('button', { name: 'Delete note...' });
        const raw = [];
        for (const [surface, target, open] of [['portal', page, trigger], ['storybook', reference, referenceTrigger]]) {
          const opening = await sampleMotion(target, popup, () => open.click());
          const escape = await sampleMotion(target, popup, () => target.keyboard.press('Escape'));
          await open.click();
          const cancel = await sampleMotion(target, popup, () => target.getByRole('button', { name: 'Cancel' }).click());
          await open.click();
          const action = surface === 'portal' ? 'Disable Auto-connect' : 'Delete space';
          const confirm = await sampleMotion(target, popup, () => target.getByRole('alertdialog')
            .getByRole('button', { name: action }).click());
          raw.push({ surface, opening, escape, cancel, confirm });
        }
        const summary = raw.map(({ surface, opening, escape, cancel, confirm }) => ({
          surface, open: summarizeOpen(opening), escape: summarizeClose(escape), cancel: summarizeClose(cancel),
          confirm: summarizeClose(confirm),
        }));
        const evidence = info.outputPath(`alert-dialog-motion-${reducedMotion}.json`);
        await writeFile(evidence, JSON.stringify({ summary, raw }));
        await info.attach(`alert-dialog-motion-${reducedMotion}.json`, {
          path: evidence, contentType: 'application/json',
        });
        expect(summary[0].open.appeared && summary[0].escape.removed && summary[0].cancel.removed).toBe(true);
        for (const action of ['open', 'escape', 'cancel', 'confirm']) {
          if (summary[1][action].animated) expect(summary[0][action].animated, action).toBe(true);
        }
        if (reducedMotion === 'no-preference') {
          await settings.getByRole('textbox', { name: 'Claude issuer URL' }).fill(ISSUER);
          await settings.getByRole('button', { name: 'Save issuer' }).click();
          await expect(trigger).toBeVisible();
        }
      }
      await reference.close();
    }
  });
}

test('operator replaces trust and sees uncertain writes', async ({ page }) => {
  await harness(page, 'light', { session: operatorForTenant(), access: access(true) });
  let trust = { tenant_id: TENANT, issuer: ISSUER, revision: 2 };
  const writes = [];
  let connectionLost = false;
  let finishWrite;
  const heldWrite = new Promise(resolve => { finishWrite = resolve; });
  await page.route(API, async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: trust });
    const update = route.request().postDataJSON();
    writes.push(update);
    trust = { tenant_id: TENANT, issuer: update.issuer, revision: trust.revision + 1 };
    if (connectionLost) {
      await heldWrite;
      // A newer server value makes the recovery read distinguishable from the edited input.
      trust = { ...trust, issuer: ISSUER + '-current', revision: trust.revision + 1 };
      return route.abort();
    }
    return route.fulfill({ json: trust });
  });
  await page.goto(ORIGIN + '/' + OLD_ROUTE);
  await expect(page).toHaveURL(ORIGIN + '/' + SETTINGS_ROUTE);
  const settings = page.getByRole('group', { name: 'Claude Auto-connect settings' });
  const issuer = settings.getByRole('textbox', { name: 'Claude issuer URL' });
  const confirm = page.getByRole('alertdialog');

  await issuer.fill(ISSUER + '-replacement');
  await settings.getByRole('button', { name: 'Save issuer' }).click();
  await expect(confirm.getByRole('heading')).toHaveText('Replace the Claude issuer?');
  await confirm.getByRole('button', { name: 'Replace issuer' }).click();
  await expect(settings.getByText('Claude issuer saved.')).toBeVisible();

  connectionLost = true;
  await issuer.fill(ISSUER + '-confirmed-by-refresh');
  await settings.getByRole('button', { name: 'Save issuer' }).click();
  await confirm.getByRole('button', { name: 'Replace issuer' }).click();
  const refresh = page.getByRole('button', { name: 'Refresh access' });
  await expect(refresh).toBeDisabled();
  finishWrite();
  await expect(settings.getByText('The result could not be confirmed.', { exact: false })).toBeVisible();
  await expect(issuer).toHaveValue(ISSUER + '-current');
  await expect(refresh).toBeEnabled();
  expect(writes).toEqual([
    { tenant_id: TENANT, issuer: ISSUER + '-replacement', expected_revision: 2 },
    { tenant_id: TENANT, issuer: ISSUER + '-confirmed-by-refresh', expected_revision: 3 },
  ]);
});

for (const [role, browserSession, inventory, redirect, tab] of [
  ['ordinary tenant member', session({ tenant_id: TENANT, tenant_admin: false }), access(false), '#/account', 'Personal space'],
  ['tenant manager', session({ tenant_id: TENANT, tenant_admin: true }), access(false), '#/account', 'Personal space'],
  ['operator without selected tenant membership', { ...operator(), tenant_id: null, tenant_admin: false }, access(true), '#/identity', 'Users'],
]) {
  test(`${role} cannot open the settings tab`, async ({ page }) => {
    await harness(page, 'light', { session: browserSession, access: inventory });
    const requested = [];
    await page.route(API + '**', route => {
      requested.push(route.request().method());
      return route.fulfill({ status: 403, json: { error: 'control_authority' } });
    });
    await page.goto(ORIGIN + '/' + SETTINGS_ROUTE);
    await expect(page).toHaveURL(ORIGIN + '/' + redirect);
    await expect(page.getByRole('tab', { name: tab })).toBeVisible();
    await expect(page.getByRole('tab', { name: 'Claude Auto-connect' })).toHaveCount(0);
    if (!inventory.operator) {
      await expect(page.getByRole('link', { name: 'Identity & Groups', exact: true })).toHaveCount(0);
      await page.goto(ORIGIN + '/' + OLD_ROUTE);
      await expect(page).toHaveURL(ORIGIN + '/' + redirect);
    }
    expect(requested).toEqual([]);
  });
}
