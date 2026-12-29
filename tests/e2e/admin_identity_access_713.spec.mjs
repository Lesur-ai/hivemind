// ACCESS-3 changed-UI evidence. HTTP/B1 authority is exercised separately by
// test_auth_browser_sessions and test_auth_browser_checkpoint, using real state.
import { playwrightTimeout } from './timeout-budget.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { ORIGIN, ROOT, routePortal } from './fixtures/portal-634.mjs';
import { smallTouchTargets } from './fixtures/portal-entry.mjs';
import { drawerActions, drawerFingerprint, openUser, sampleMotion, summarizeClose, summarizeOpen, userRow } from './fixtures/user-drawer.mjs';

const ENTRY = fs.readFileSync(path.join(ROOT, 'src/live_mem/static/admin-react.html'), 'utf8');
const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const IDENTITY_2190 = path.join(ROOT, '.artifacts/identity-2190');
fs.mkdirSync(IDENTITY_2190, { recursive: true });
const IDENTITY_2228 = path.join(ROOT, '.artifacts/identity-2228');
fs.mkdirSync(IDENTITY_2228, { recursive: true });
const views = [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }];
const resource = role => role === 'manage' ? ['manage', 'read', 'write'] : role === 'write' ? ['read', 'write'] : ['read'];
const spaceGrant = (resource_id, actions) => ({ resource_kind: 'space', resource_id, actions });
// #2134: the shared explanation shown whenever a space grant of the new agent uses Manage.
const manageNotice = dialog => dialog.getByText('Manage lets an agent administer a space', { exact: true });
async function expectManageNotice(dialog) {
  await expect(manageNotice(dialog)).toBeVisible();
  // Announced to assistive technologies; no link while the documentation is unpublished (#1688).
  const notice = dialog.getByRole('alert').filter({ hasText: 'Manage lets an agent administer a space' });
  await expect(notice).toContainText('most agents need only Read + write');
  await expect(notice.getByRole('link')).toHaveCount(0);
}

// `store` serves the store session view, which names the selected tenant (#1740 R1-F2).
async function portal(page, role, theme, { store = false } = {}) {
  await routePortal(page);
  await page.route(`${ORIGIN}/`, route => route.fulfill({ contentType: 'text/html', body: ENTRY }));
  await page.route(`${ORIGIN}/api/spaces`, route => route.fulfill({ status: 401, json: {} }));
  await page.addInitScript(value => localStorage.setItem('hivemind.portal.theme', value), theme);
  const calls = [];
  const auth = { signedOut: false, requireAgentDeleteStepUp: false };
  const view = { operator: role === 'admin', user_id: id(1), expires_at_utc: '2099-01-01T00:00:00Z', scopes: { actions: resource(role), capability_flags: [], operator_scope: role === 'admin' ? 'deployment_operator' : 'none' },
    users: [{ user_id: id(1), display_email: 'owner@example.org', status: 'active', source: 'jit', directory_managed: false, effective_rights: [{ resource_kind: 'space', resource_id: 'team-research', actions: resource(role) }] }],
    service_accounts: [], agents: [{ agent_id: id(2), display_name: 'Research assistant', status: 'active', association_kind: 'user', associated_principal_id: id(1), association_revision: 1, creator: { kind: 'user', user_id: id(1) }, effective_rights: [{ resource_kind: 'space', resource_id: 'team-research', actions: resource(role) }] }],
    credentials: [], groups: [{ group_id: id(3), display_name: 'Research team', status: 'active', source: 'local', can_manage_members: ['manage', 'admin'].includes(role),
      effective_rights: [{ resource_kind: 'space', resource_id: 'team-research', actions: resource(role) }] }], memberships: [{ membership_id: id(9), group_id: id(3), member_kind: 'user', member_id: id(1), status: 'active', source: 'local', effective_rights: [{ resource_kind: 'space', resource_id: 'team-research', actions: resource(role) }] }],
    projects: [{ project_id: id(4), display_name: 'Research', status: 'active', actions: resource(role) }], space_projects: [], grants: [],
    delegated_reductions_available: true,
    spaces: [{ space_id: 'team-research', actions: resource(role) }], personal_spaces: [{ binding_id: id(5), space_id: 'personal-opaque', user_id: id(1), provisioning_state: 'committed' }],
    providers: [{ oidc_connection_id: id(6), display_name: 'Research identity provider', issuer: 'https://id.example.org', status: 'active', client_id: 'portal' }],
  };
  await page.route(`${ORIGIN}/api/auth17/browser/**`, async route => {
    const endpoint = new URL(route.request().url()).pathname.split('/browser/')[1];
    if (endpoint === 'providers') return route.fulfill({ json: { providers: [{ connection_id: id(6), issuer: 'https://id.example.org' }] } });
    if (endpoint === 'session') return auth.signedOut ? route.fulfill({ status: 403, json: { error: 'browser_auth_refused' } }) : route.fulfill({ json: { user_id: id(1), email: 'owner@example.org', email_authority: 'profile', email_verifier: 'https://id.example.org', expires_at_utc: view.expires_at_utc,
      connection_id: id(6), operator_scope: view.scopes.operator_scope, operator_available: role === 'admin', permissions: ['read'],
      ...(store ? { tenant_id: id(20), tenant_name: 'Research' } : {}) } });
    if (endpoint === 'access') return route.fulfill({ json: view });
    if (endpoint === 'access/actions') {
      const body = route.request().postDataJSON(); calls.push(body);
      if (body.route === 'agents' || body.route === 'self.agents') {
        const value = body.request;
        const row = { agent_id: view.agents.some(row => row.agent_id === id(7)) ? id(700 + calls.length) : id(7),
          display_name: value.display_name || value.name, status: 'active',
          association_kind: value.association_kind || 'user', associated_principal_id: body.route === 'self.agents' ? id(1) : value.associated_principal_id,
          association_revision: 1, creator: { kind: 'user', user_id: id(1) } };
        view.agents.push(row); return route.fulfill({ json: { ...row, status: 'committed' } });
      }
      if (body.route === 'self.agents.rename' || body.route === 'self.agents.delete') {
        if (body.route === 'self.agents.delete' && auth.requireAgentDeleteStepUp) {
          return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
        }
        const agent = view.agents.find(row => row.agent_id === body.request.agent_id);
        if (!agent || agent.association_revision !== body.request.expected_revision) {
          return route.fulfill({ status: 503, json: { error: 'control_conflict' } });
        }
        if (body.route === 'self.agents.rename') agent.display_name = body.request.name;
        else agent.status = 'deleted';
        agent.association_revision += 1;
        return route.fulfill({ json: { status: 'committed' } });
      }
      if (body.route === 'self.agents.space-grant') {
        const { agent_id, space_id, level } = body.request;
        const agent = view.agents.find(row => row.agent_id === agent_id);
        view.grants = view.grants.filter(row => row.recipient_id !== agent_id || row.resource_kind !== 'space' || row.resource_id !== space_id);
        agent.effective_rights = agent.effective_rights.filter(row => row.resource_kind !== 'space' || row.resource_id !== space_id);
        if (level) {
          const right = spaceGrant(space_id, resource(level));
          view.grants.push({ ...right, grant_id: id(10), recipient_kind: 'agent', recipient_id: agent_id, status: 'active' });
          agent.effective_rights.push(right);
        }
        return route.fulfill({ json: { status: 'committed' } });
      }
      if (body.route === 'credentials' || body.route === 'self.credentials') {
        view.credentials.push({ credential_id: id(8), principal_id: body.request.agent_id, description: body.request.description ?? null,
          expires_at_utc: view.expires_at_utc, revoked_at_utc: null, effective_rights: [] });
        return route.fulfill({ json: { status: 'committed', credential_id: id(8), secret: 'hm_test_only_713' } });
      }
      if (body.route === 'self.revocations') {
        const credential = view.credentials.find(row => row.credential_id === body.request.credential_id);
        if (credential) {
          credential.revoked_at_utc = '2026-11-07T12:00:00Z';
          return route.fulfill({ json: { status: 'committed' } });
        }
      }
      return route.fulfill({ status: 403, json: { error: 'control_authority' } });
    }
    if (endpoint === 'personal-space') return route.fulfill({ json: { status: 'committed', space_id: 'personal-opaque' } });
    if (endpoint === 'personal-space/content') return route.fulfill({ json: { status: 'ok', space_id: 'personal-opaque', files: [{ filename: 'owner.md', content: '<script>safe text</script>' }], notes: [] } });
    if (endpoint === 'rotate') return route.fulfill({ json: { status: 'ok' } });
    if (endpoint === 'logout') { auth.signedOut = true; return route.fulfill({ json: { status: 'ok' } }); }
    return route.fulfill({ status: 403, json: { error: 'control_authority' } });
  });
  return { calls, view, auth };
}

// #1593/#1682: the Portal opens from the session; Account and Users & Groups are routed screens of
// its shell, reached from its navigation or by URL, never the sign-in card.
async function openNav(page, name) {
  // Below 1024px the navigation is a drawer: open it like a person would (aria-expanded tells its state).
  const menu = page.getByRole('button', { name: 'Menu', exact: true }).first();
  if (await page.evaluate(() => innerWidth < 1024) && await menu.getAttribute('aria-expanded') !== 'true') await menu.click();
  await page.getByRole('link', { name, exact: true }).click();
}
// Operators manage identities under Users & Groups; everyone's own account is Account.
async function openIdentity(page, screen = 'identity') {
  await page.goto(`${ORIGIN}/`);
  await openNav(page, screen === 'identity' ? 'Users & Groups' : 'Account');
  await expect(page.getByRole('heading', { name: screen === 'identity' ? 'Users & Groups' : 'Account', exact: true })).toBeVisible();
}
const screenOf = role => role === 'admin' ? 'identity' : 'account';
// #1740: each section's create/change form is a DS dialog opened from its section action.
async function openForm(page, name) {
  await page.getByRole('button', { name, exact: true }).click();
  const dialog = page.getByRole('dialog', { name, exact: true });
  await expect(dialog).toBeVisible();
  return dialog;
}
// #2190: the computed look of a DS drawer (panel, header, title, description, footer, close control), so the group
// drawer is held to the Account agent drawer it is modelled on instead of judged by eye. Heights are left out: they follow content.
async function drawerMetrics(dialog) {
  return dialog.evaluate(root => {
    const part = slot => root.matches(`[data-slot="${slot}"]`) ? root : root.querySelector(`[data-slot="${slot}"]`) || root.closest(`[data-slot="${slot}"]`);
    const pick = (node, names) => { const style = getComputedStyle(node); return Object.fromEntries(names.map(name => [name, style[name]])); };
    const box = ['paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft'];
    const header = part('drawer-header'), footer = part('drawer-footer'), popup = part('drawer-popup') || part('drawer-panel');
    const title = header.querySelector('h1, h2, h3, [id]'), close = header.querySelector('button');
    const description = [...header.querySelectorAll('p, div')].find(node => node.textContent.trim() && node !== title && !node.contains(title) && !node.contains(close));
    const text = node => node && pick(node, ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'color']);
    const size = node => { const rect = node.getBoundingClientRect(); return { width: Math.round(rect.width), height: Math.round(rect.height) }; };
    return {
      popup: { ...pick(popup, ['backgroundColor', 'borderRadius', 'boxShadow']), width: size(popup).width },
      header: pick(header, [...box, 'gap', 'borderBottomWidth', 'borderBottomColor']),
      title: text(title), description: text(description),
      footer: pick(footer, [...box, 'gap', 'justifyContent', 'borderTopWidth', 'borderTopColor']),
      close: size(close),
    };
  });
}
// #2190 Storybook comparison: the computed look of each DS part of the candidate, written next to the captures so
// `DESIGN/.../PLAN-2190-group-drawer-evidence/compare-storybook.mjs` can set it against the same parts of the pinned DS Storybook.
const MEASURED = ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'color', 'backgroundColor',
  'borderTopWidth', 'borderTopStyle', 'borderTopColor', 'borderBottomWidth', 'borderBottomStyle', 'borderBottomColor',
  'borderLeftWidth', 'borderRightWidth', 'borderTopLeftRadius', 'borderTopRightRadius', 'borderBottomLeftRadius', 'borderBottomRightRadius',
  'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'columnGap', 'rowGap', 'justifyContent', 'boxShadow', 'opacity'];
async function measureParts(page, parts, file, directory = IDENTITY_2190) {
  const out = {};
  for (const [name, selector] of Object.entries(parts)) {
    const node = page.locator(selector).first();
    // A popup and its backdrop fade in: measure them once settled, not mid-transition.
    if ((name.endsWith('.popup') || name.endsWith('.backdrop')) && await node.count()) await expect(node).toHaveCSS('opacity', '1');
    out[name] = await node.count() ? await node.evaluate((el, props) => {
      const style = getComputedStyle(el), rect = el.getBoundingClientRect();
      return { ...Object.fromEntries(props.map(prop => [prop, style[prop]])), width: Math.round(rect.width), height: Math.round(rect.height),
        icon: el.querySelector('svg')?.innerHTML.replace(/ class="[^"]*"/g, '') ?? null };
    }, MEASURED) : null;
  }
  fs.writeFileSync(path.join(directory, file), JSON.stringify(out, null, 2));
  return out;
}
const DRAWER_PARTS = {
  'drawer.popup': '[data-slot="drawer-popup"]', 'drawer.backdrop': '[data-slot="drawer-backdrop"]', 'drawer.header': '[data-slot="drawer-header"]',
  'drawer.title': '[data-slot="drawer-header"] h2', 'drawer.description': '[data-slot="drawer-header"] p', 'drawer.close': '[data-slot="drawer-header"] button',
  'drawer.footer': '[data-slot="drawer-footer"]',
  'button.secondary.md': '[data-slot="drawer-footer"] button[data-variant="secondary"]', 'button.danger.md': '[data-slot="drawer-footer"] button[data-variant="danger"]',
  'button.secondary.sm': '[data-slot="drawer-panel"] [data-slot="table"] button[data-variant="secondary"]',
  'lozenge.success': '[data-slot="drawer-panel"] [data-slot="lozenge"]',
  'table.head': '[data-slot="drawer-panel"] [data-slot="table-head"]', 'table.cell': '[data-slot="drawer-panel"] [data-slot="table-cell"]',
};
const DIALOG_PARTS = {
  'dialog.popup': '[data-slot="dialog-popup"]', 'dialog.backdrop': '[data-slot="dialog-backdrop"]', 'dialog.header': '[data-slot="dialog-header"]',
  'dialog.title': '[data-slot="dialog-header"] h2', 'dialog.description': '[data-slot="dialog-header"] p', 'dialog.close': '[data-slot="dialog-header"] button',
  'dialog.footer': '[data-slot="dialog-footer"]',
  'dialog.button.secondary': '[data-slot="dialog-footer"] button[data-variant="secondary"]', 'dialog.button.danger': '[data-slot="dialog-footer"] button[data-variant="danger"]',
  'banner.danger': '[data-slot="dialog-popup"] [data-slot="banner"][data-status="danger"]',
};
// #2263: the same 44px check, one control at a time once scrolled to the middle of its scroll container. A drawer
// whose content scrolls can otherwise leave a control half under its footer at the panel's edge, where the footer
// (not another control) takes the pointer region; the person taps it once scrolled into view.
async function centredTouchTargets(page, selector) {
  const controls = page.locator(selector);
  const found = [];
  for (let index = 0; index < await controls.count(); index++) {
    const control = controls.nth(index);
    if (!await control.isVisible()) continue;
    await control.evaluate(node => { node.scrollIntoView({ block: 'center' }); node.setAttribute('data-touch-probe', ''); });
    found.push(...await smallTouchTargets(page, '[data-touch-probe]'));
    await control.evaluate(node => node.removeAttribute('data-touch-probe'));
  }
  return found;
}
// Row actions sit in one labelled menu per row, with explicit item labels.
async function rowAction(page, table, row, item) {
  await page.getByRole('table', { name: table, exact: true }).getByRole('button', { name: `Actions for ${row}`, exact: true }).click();
  await page.getByRole('menuitem', { name: item, exact: true }).click();
}

// #2264: a person or an agent in a list is its decorative DS Avatar (sm) and its name (the SpacePerson pattern of
// the accepted Spaces screen), never a bare or bold name. `names` are the expected first-column names, in any order.
// With `evidence`, the measured layout and the avatar's computed style are kept next to a capture of the list.
async function expectPersonColumn(table, names, evidence) {
  const { cells, layout } = await table.evaluate(node => {
    const rows = [...node.querySelectorAll('[data-slot="table-body"] [data-slot="table-row"]')];
    const wrapper = node.closest('.hm-identity-table');
    const avatar = rows[0].querySelector('[data-slot="avatar"]');
    const style = getComputedStyle(avatar ?? rows[0]), around = getComputedStyle((avatar ?? rows[0]).parentElement);
    return {
      cells: rows.map(row => {
        const cell = row.querySelector('[data-slot="table-cell"]');
        const avatars = [...cell.querySelectorAll('[data-slot="avatar"]')];
        return { text: cell.firstElementChild?.textContent ?? '', avatars: avatars.length,
          decorative: avatars.every(avatar => avatar.getAttribute('aria-hidden') === 'true' && !avatar.hasAttribute('role')),
          sizes: avatars.map(avatar => avatar.getAttribute('data-size')), bold: !!cell.querySelector('strong') };
      }),
      layout: { rowHeights: rows.map(row => Math.round(row.getBoundingClientRect().height)),
        columnWidths: [...rows[0].children].map(cell => Math.round(cell.getBoundingClientRect().width)),
        tableScrolls: wrapper.scrollWidth > wrapper.clientWidth + 1, pageScrolls: document.documentElement.scrollWidth > innerWidth + 1,
        avatar: { ...Object.fromEntries(['width', 'height', 'borderTopLeftRadius', 'display', 'overflow', 'position', 'flexShrink', 'verticalAlign']
          .map(prop => [prop, style[prop]])), children: [...(avatar?.children ?? [])].map(child => child.tagName.toLowerCase()).join(','),
          around: { display: around.display, alignItems: around.alignItems, columnGap: around.columnGap } } },
    };
  });
  if (evidence) {
    const output = path.join(ROOT, '.artifacts/identity-2264'); fs.mkdirSync(output, { recursive: true });
    fs.writeFileSync(path.join(output, `${evidence}.json`), JSON.stringify(layout, null, 2));
    await table.screenshot({ path: path.join(output, `${evidence}.png`), animations: 'disabled' });
  }
  expect(cells.map(cell => cell.text).sort()).toEqual([...names].sort());
  for (const cell of cells) expect(cell, `${cell.text} has one decorative sm avatar and is not bold text`)
    .toMatchObject({ avatars: 1, decorative: true, sizes: ['sm'], bold: false });
  expect(layout.pageScrolls).toBe(false);
}

async function expectIdentityHeadingSpacing(page) {
  const headings = await page.locator('#identityPage :is(h1,h2,h3)').evaluateAll(nodes =>
    nodes.filter(node => node.getBoundingClientRect().height).map(node => ({
      text: node.textContent, top: getComputedStyle(node).marginTop, bottom: getComputedStyle(node).marginBottom,
    })));
  // The screen title and at least one section heading (the sign-in card's own headings no longer share the page).
  expect(headings.length).toBeGreaterThan(1);
  expect(headings.filter(heading => heading.top !== '0px' || heading.bottom !== '0px')).toEqual([]);
}

for (const viewport of views) for (const theme of ['light', 'dark']) for (const role of ['read', 'write', 'manage', 'admin']) {
  test(`${role} ${viewport.width} ${theme}: real built identity controls and role boundaries`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const failures = [];
    page.on('pageerror', failure => failures.push(failure.message));
    const state = await portal(page, role, theme);
    if (role === 'admin' && viewport.width === 1440 && theme === 'light') {
      // #1995 projects the verified display name in the operator inventory.
      state.view.users.push({ user_id: id(91), display_name: 'Camille Durand', display_email: 'camille@example.org', status: 'active' });
      state.view.agents.push({ ...state.view.agents[0], agent_id: id(92), display_name: 'Analysis agent', associated_principal_id: id(91) });
    }
    let agentDrawer = null;
    // A second member of the group, for the member actions the drawer offers a manager.
    state.view.users.push({ user_id: id(93), display_email: 'colleague@example.org', status: 'active', source: 'jit', directory_managed: false, effective_rights: [] });
    state.view.memberships.push({ membership_id: id(94), group_id: id(3), member_kind: 'user', member_id: id(93), status: 'active', source: 'local', effective_rights: [] });
    // #2263: an agent member, shown like a person with its kind.
    state.view.memberships.push({ membership_id: id(95), group_id: id(3), member_kind: 'agent', member_id: id(2), status: 'active', source: 'local', effective_rights: [] });
    const multiSpaceDefault = role === 'read' && viewport.width === 1440 && theme === 'light';
    if (multiSpaceDefault) state.view.spaces.push({ space_id: 'team-library', actions: ['read'] },
      { space_id: 'personal-opaque', actions: ['read'] });
    const expiry = '2099-08-10T12:30:00Z';
    state.view.credentials.push({ credential_id: id(18), principal_id: id(2), expires_at_utc: expiry, revoked_at_utc: null, effective_rights: [] });
    await openIdentity(page, screenOf(role));
    await page.locator('html').evaluate((node, value) => node.setAttribute('data-hm-theme', value), theme);
    await expectIdentityHeadingSpacing(page);
    await expect(page.getByRole('tab', { name: 'Identity providers', exact: true })).toHaveCount(role === 'admin' ? 1 : 0);
    await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveCount(role === 'admin' ? 1 : 0);
    const agentTab = role === 'admin' ? 'Agents and credentials' : 'Agents';
    const agents = page.getByRole('tabpanel', { name: agentTab, exact: true });
    await page.getByRole('tab', { name: agentTab, exact: true }).click();
    await expectIdentityHeadingSpacing(page);
    const creation = await openForm(page, 'Create agent');
    await expect(creation.getByRole('combobox', { name: 'Association', exact: true })).toHaveCount(role === 'admin' ? 1 : 0);
    if (role === 'read') {
      const width = await creation.evaluate(dialog => dialog.getBoundingClientRect().width);
      expect(width).toBeGreaterThan(Math.min(600, viewport.width - 40));
      expect(width).toBeLessThan(viewport.width);
      const output = path.join(ROOT, '.artifacts/agent-space-access');
      fs.mkdirSync(output, { recursive: true });
      await creation.screenshot({ path: path.join(output, `all-${viewport.width}-${theme}.png`), animations: 'disabled' });
      if (multiSpaceDefault) {
        await creation.getByRole('combobox', { name: 'Access level' }).click();
        await expect(page.getByRole('option', { name: 'Read + write', exact: true })).toBeDisabled();
        await expect(page.getByRole('option', { name: 'Read + write + manage', exact: true })).toBeDisabled();
        await page.keyboard.press('Escape');
      }
    }
    await creation.getByRole('textbox', { name: 'Agent name', exact: true }).fill(`Worker ${viewport.width} <script>hostile</script>`);
    await creation.getByRole('button', { name: 'Create agent', exact: true }).click();
    if (role !== 'admin') {
      const offer = page.getByRole('dialog', { name: 'Issue API token', exact: true });
      await expect(offer).toContainText('Issue a token for Worker');
      expect(state.calls).toHaveLength(1);
      await offer.getByRole('button', { name: 'Later', exact: true }).click();
    }
    await expect(agents).toContainText(`Worker ${viewport.width} <script>hostile</script>`);
    const shot = list => `${list}-${role === 'admin' ? 'operator' : 'account'}-${viewport.width}-${theme}`;
    await expectPersonColumn(agents.getByRole('table', { name: 'Agents', exact: true }), state.view.agents.map(row => row.display_name), shot('agents'));
    if (role === 'admin') {
      // The user an agent is associated with is a person too: avatar and name, without the kind prefix; a standalone
      // agent stays text (#2264). Rows follow the order of the inventory.
      const association = await agents.getByRole('table', { name: 'Agents', exact: true }).locator('[data-slot="table-body"] [data-slot="table-row"]')
        .evaluateAll(rows => rows.map(row => { const cell = row.querySelectorAll('[data-slot="table-cell"]')[2]; const avatars = cell.querySelectorAll('[data-slot="avatar"]');
          return { text: cell.textContent, avatars: avatars.length, decorative: [...avatars].every(avatar => avatar.getAttribute('aria-hidden') === 'true'), sizes: [...avatars].map(avatar => avatar.getAttribute('data-size')) }; }));
      expect(association).toEqual(state.view.agents.map(agent => agent.association_kind === 'user'
        ? { text: state.view.users.find(user => user.user_id === agent.associated_principal_id).display_name
          ?? state.view.users.find(user => user.user_id === agent.associated_principal_id).display_email, avatars: 1, decorative: true, sizes: ['sm'] }
        : { text: 'Standalone — no user', avatars: 0, decorative: true, sizes: [] }));
    }
    // The operator's credentials name the agent that holds each one in the same way.
    if (role === 'admin') await expectPersonColumn(agents.getByRole('table', { name: 'Credentials', exact: true }),
      state.view.credentials.map(row => state.view.agents.find(agent => agent.agent_id === row.principal_id).display_name), shot('credentials'));
    const call = state.calls.at(-1);
    expect(call.route).toBe(role === 'admin' ? 'agents' : 'self.agents');
    if (role === 'admin') {
      expect(call.request.association_kind).toBe('none');
      expect(call.request.associated_principal_id).toBe(null);
      const inventory = page.getByRole('table', { name: 'Agents', exact: true });
      await expect(inventory).toContainText('Standalone — no user');
      await inventory.getByRole('row', { name: /^Worker .*open details$/ }).getByRole('cell').first().click();
      const system = page.getByRole('dialog', { name: /^Worker / });
      await expect(system).toContainText('System Agent');
      await expect(system).not.toContainText('Administrative creator');
      await page.keyboard.press('Escape');
      await expect(system).toHaveCount(0);
      if (viewport.width === 1440 && theme === 'light') {
        await inventory.getByRole('row', { name: 'Analysis agent, open details', exact: true }).getByRole('cell').first().click();
        const detail = page.getByRole('dialog', { name: 'Analysis agent', exact: true });
        await expect(detail).toContainText('Current rights');
        await expect(detail).toContainText('team-research');
        await page.getByRole('button', { name: 'Open owner: Camille Durand', exact: true }).click();
        const owner = page.getByRole('dialog', { name: 'Camille Durand', exact: true });
        await expect(owner).toContainText(id(91));
        await expect(owner).not.toContainText('camille@example.org');
        await owner.getByRole('button', { name: 'Back to agent', exact: true }).click();
        await expect(page.getByRole('dialog', { name: 'Analysis agent', exact: true })).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(page.getByRole('dialog')).toHaveCount(0);
      }
    } else {
      expect(call.request.resources).toEqual([spaceGrant('team-research', ['read']),
        ...(multiSpaceDefault ? [spaceGrant('team-library', ['read'])] : [])]);
      const inventory = agents.getByRole('table', { name: 'Agents', exact: true });
      const research = inventory.getByRole('button', { name: 'Manage Research assistant', exact: true });
      const tokens = page.getByRole('table', { name: 'API tokens', exact: true });
      await expect(agents.getByRole('table', { name: 'Credentials', exact: true })).toHaveCount(0);
      await expect(tokens).toHaveCount(0);
      await expect(agents.getByRole('button', { name: 'Issue API token', exact: true })).toHaveCount(0);
      await research.focus();
      await page.keyboard.press('Enter');
      const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
      await expect(drawer).toBeVisible();
      agentDrawer = await drawerMetrics(drawer);
      await expect(drawer.getByRole('button', { name: 'Open owner: Your account', exact: true })).toBeVisible();
      await expect(drawer.getByRole('table', { name: 'API tokens', exact: true })).toContainText('00000018');
      expect(await drawer.locator('[data-slot="drawer-panel"]').evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(drawer).toHaveCount(0);
      await expect(research).toBeFocused();
      await inventory.getByRole('button', { name: /^Manage Worker / }).click();
      await expect(page.getByText('No API tokens yet', { exact: true })).toBeVisible();
      await expect(tokens).toHaveCount(0);
      await page.getByRole('button', { name: 'Close agent drawer', exact: true }).click();
    }
    if (role === 'admin') {
      // #2195: the operator has no Projects and rights tab any more; projects are created, opened and granted in Memory
      // Operations (its Create project… is asserted with the request it sends in admin_identity_routes_1682).
      await expect(page.getByRole('tab', { name: 'Projects and rights', exact: true })).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Create project', exact: true })).toHaveCount(0);
    } else {
      // A delegated manager keeps the tab under Account; project creation is the operator's only.
      await page.getByRole('tab', { name: 'Projects and rights', exact: true }).click();
      await expectIdentityHeadingSpacing(page);
      await expect(page.getByRole('button', { name: 'Create project', exact: true })).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Grant resource access', exact: true })).toHaveCount(role === 'manage' ? 1 : 0);
    }
    await page.getByRole('tab', { name: 'Groups', exact: true }).click();
    await expectIdentityHeadingSpacing(page);
    await expect(page.getByRole('table', { name: 'Groups', exact: true })).toContainText('Research team');
    // #2190: a group is managed in a drawer opened from its row. The separate memberships table and its section
    // button are gone from the tab; every action they offered is in the drawer, under the same rights.
    await expect(page.getByRole('table', { name: 'Direct memberships', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Add direct member', exact: true })).toHaveCount(0);
    if (role === 'admin') await page.screenshot({ path: path.join(IDENTITY_2190, `groups-list-${viewport.width}-${theme}.png`), animations: 'disabled' });
    const groupRow = page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true });
    // #2263 (design gate step 2.2): the row opens the drawer, so it is a 44px pointer target at every width.
    expect(await groupRow.evaluate(row => row.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44);
    await groupRow.focus();
    await page.keyboard.press('Enter');
    const groupDrawer = page.getByRole('dialog', { name: 'Research team', exact: true });
    await expect(groupDrawer).toBeVisible();
    // Name, the access the group gives, and its members with their state.
    await expect(groupDrawer.getByRole('region', { name: 'Access given by this group', exact: true })).toContainText('team-research');
    const members = groupDrawer.getByRole('table', { name: 'Group members', exact: true });
    await expect(members).toContainText('owner@example.org');
    // #2263: the content uses the DS elements meant for it. The open group's row is marked selected (and only it).
    // The page behind the modal drawer is hidden from the accessibility tree, so the row is found by its label.
    const listed = page.locator('table[aria-label="Groups"] tbody tr');
    await expect(listed.and(page.locator('[aria-label="Research team, open group"]'))).toHaveAttribute('data-selected', '');
    await expect(listed.and(page.locator('[data-selected]'))).toHaveCount(1);
    // The access: resource, then its level in a DS Badge with the level's label, as the Account agent drawer shows it.
    const access = groupDrawer.getByRole('table', { name: 'Access given by this group', exact: true });
    await expect(access.getByRole('row', { name: /team-research/ }).locator('[data-slot="badge"]'))
      .toHaveText({ read: 'Read', write: 'Read + write', manage: 'Manage', admin: 'Read' }[role]);
    await expect(access).toContainText('Space');
    await expect(access).not.toContainText('space:');
    // Each member: decorative Avatar and name (Spaces' owner pattern), its kind as secondary text, no "user:" prefix.
    const memberCells = members.locator('tbody tr td:first-child');
    await expect(memberCells).toHaveText([/^owner@example\.orgUser$/, /^colleague@example\.orgUser$/, /^Research assistantAgent$/]);
    for (const cell of await memberCells.all()) {
      await expect(cell.locator('[data-slot="avatar"][aria-hidden="true"]')).toHaveCount(1);
      await expect(cell.locator('small')).toHaveCount(1);
    }
    // Statuses read as words.
    await expect(groupDrawer.locator('[data-slot="lozenge"]').first()).toHaveText('Active');
    // #1740: a member's current rights stay reachable, one level down, with a way back.
    await members.getByRole('row', { name: 'owner@example.org in Research team, open details', exact: true }).getByRole('cell').first().click();
    await expect(groupDrawer).toContainText('Member current rights (all sources)');
    await expect(groupDrawer).toContainText('team-research');
    await expect(groupDrawer.getByRole('table', { name: 'Member current rights', exact: true }).locator('[data-slot="badge"]'))
      .toHaveText({ read: 'Read', write: 'Read + write', manage: 'Manage', admin: 'Read' }[role]);
    await groupDrawer.getByRole('button', { name: 'Back to group', exact: true }).click();
    await expect(members).toBeVisible();
    // The same rights as before decide the actions: add and remove for a group manager, delete for the operator only.
    const manages = ['admin', 'manage'].includes(role);
    // Conformity to the Account agent drawer (the model), measured on the same DS parts in the same session.
    const groupMetrics = await drawerMetrics(groupDrawer);
    if (role !== 'admin') {
      expect(agentDrawer).not.toBeNull();
      expect(groupMetrics).toEqual(agentDrawer);
    } else expect(groupMetrics.popup.width).toBeGreaterThan(0);
    await expect(groupDrawer.getByRole('button', { name: 'Add member', exact: true })).toHaveCount(manages ? 1 : 0);
    // Nobody removes their own membership as a group manager; the operator may, and a manager may remove a colleague.
    await expect(groupDrawer.getByRole('button', { name: 'Actions for owner@example.org in Research team', exact: true })).toHaveCount(role === 'admin' ? 1 : 0);
    await expect(groupDrawer.getByRole('button', { name: 'Actions for colleague@example.org in Research team', exact: true })).toHaveCount(manages ? 1 : 0);
    await expect(groupDrawer.getByRole('button', { name: 'Delete group', exact: true })).toHaveCount(role === 'admin' ? 1 : 0);
    expect(await groupDrawer.locator('[data-slot="drawer-panel"]').evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    // Comparison evidence (#2190): the operator's drawer at every width and theme, a group manager's at two.
    if (role === 'admin') await measureParts(page, DRAWER_PARTS, `product-drawer-${viewport.width}-${theme}.json`);
    if (role === 'admin' || (role === 'manage' && (viewport.width === 1440 && theme === 'light' || viewport.width === 390 && theme === 'dark'))) {
      await page.screenshot({ path: path.join(IDENTITY_2190, `group-drawer-${role}-${viewport.width}-${theme}.png`), animations: 'disabled' });
    }
    expect(await centredTouchTargets(page, '[role="dialog"] :is(button, [role="tab"])')).toEqual([]);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(groupRow).toBeFocused();
    await expect(groupRow).not.toHaveAttribute('data-selected');
    // The personal space is the person's own: Account for everyone, the operator included.
    if (role === 'admin') {
      await openNav(page, 'Account');
      await expect(page.getByRole('tab', { name: 'Personal space', exact: true })).toBeVisible();
      const ownAgents = page.getByRole('tab', { name: 'Agents', exact: true });
      await expect(ownAgents).toBeVisible();
      if (viewport.width === 1440 && theme === 'light') {
        await ownAgents.click();
        const own = page.getByRole('tabpanel', { name: 'Agents', exact: true });
        await expect(own).toContainText('Research assistant');
        await expect(own).not.toContainText('Worker 1440');
        const form = await openForm(page, 'Create agent');
        await expect(form.getByRole('combobox', { name: 'Association', exact: true })).toHaveCount(0);
        await form.getByRole('textbox', { name: 'Agent name', exact: true }).fill('My own agent');
        await form.getByRole('button', { name: 'Create agent', exact: true }).click();
        await page.getByRole('dialog', { name: 'Issue API token', exact: true }).getByRole('button', { name: 'Later', exact: true }).click();
        await expect(own).toContainText('My own agent');
        expect(state.calls.at(-1)).toMatchObject({ route: 'self.agents', request: { name: 'My own agent', resources: [spaceGrant('team-research', ['read'])] } });
        await page.getByRole('tab', { name: 'Personal space', exact: true }).click();
      }
    } else await page.getByRole('tab', { name: 'Personal space', exact: true }).click();
    await expectIdentityHeadingSpacing(page);
    await expect(page.getByText('personal-opaque', { exact: true })).toBeVisible();
    const credentials = page.getByRole('region', { name: 'Active agent credentials', exact: true });
    const credential = credentials.getByRole('row', { name: /Research assistant.*API token …00000018/ });
    await expect(credential).toHaveCount(1);
    await expect(credentials.getByRole('row')).toHaveCount(2);
    await expectPersonColumn(credentials.getByRole('table', { name: 'Active agent credentials', exact: true }), ['Research assistant'], `account-credentials-${role === 'admin' ? 'operator' : 'account'}-${viewport.width}-${theme}`);
    await expect(credentials.getByRole('columnheader', { name: 'Connection', exact: true })).toHaveCount(0);
    await expect(credentials).toContainText('Client connection status is unknown here.');
    await page.getByRole('button', { name: 'Read personal Mid', exact: true }).click();
    await page.getByText('owner.md', { exact: true }).click();
    await expect(page.locator('.hm-identity-content')).toHaveText('<script>safe text</script>');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    expect(await page.evaluate(() => Object.values(localStorage).some(value => value.includes('hm_test_only_713')))).toBe(false);
    expect(failures).toEqual([]);
    const output = path.join(ROOT, '.artifacts/identity-713'); fs.mkdirSync(output, { recursive: true });
    await page.screenshot({ path: path.join(output, `${role}-${viewport.width}-${theme}.png`), animations: 'disabled' });
  });
}

test('Account agent creation grants selected space rights and offers an API token after commit', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: {
      writeText: async value => { window.demoTokenCopied = value === 'hm_test_only_713'; },
    } });
  });
  const { calls, view } = await portal(page, 'manage', 'dark', { store: true });
  view.spaces.push({ space_id: 'team-library', actions: ['read'] }, { space_id: 'team-notes', actions: resource('write') },
    { space_id: 'operator-only', actions: [] },
    { space_id: 'personal-opaque', actions: resource('manage') });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();

  const creation = await openForm(page, 'Create agent');
  const create = creation.getByRole('button', { name: 'Create agent', exact: true });
  expect(await smallTouchTargets(page, '[data-slot="dialog-popup"] :is(button, [data-slot="input-control"])')).toEqual([]);
  expect(await creation.getByRole('radio').evaluateAll(radios => radios.map(radio =>
    radio.closest('label').getBoundingClientRect().height))).toEqual([44, 44, 44]);
  await creation.getByRole('textbox', { name: 'Agent name' }).fill('Library assistant');
  await expect(creation.getByRole('radio', { name: 'Give access to all available spaces' })).toBeChecked();
  await expect(creation.getByRole('status')).toHaveText('3 spaces · Read access');
  await creation.getByRole('radio', { name: 'Choose spaces' }).click();
  await expect(create).toBeDisabled();

  const spaceSearch = creation.getByRole('combobox', { name: 'Add space' });
  await spaceSearch.fill('research');
  await page.getByRole('option', { name: 'team-research', exact: true }).click();
  await spaceSearch.fill('library');
  await page.getByRole('option', { name: 'team-library', exact: true }).click();
  await expect(manageNotice(creation)).toHaveCount(0);
  await creation.getByRole('combobox', { name: 'Access for team-research' }).click();
  await page.getByRole('option', { name: 'Read + write + manage', exact: true }).click();
  await expectManageNotice(creation);
  await creation.getByRole('combobox', { name: 'Access for team-library' }).click();
  await expect(page.getByRole('option', { name: 'Read + write', exact: true })).toBeDisabled();
  await page.keyboard.press('Escape');
  const output = path.join(ROOT, '.artifacts/agent-space-access');
  fs.mkdirSync(output, { recursive: true });
  const selectedScreenshot = path.join(output, 'choose-390-dark.png');
  await creation.screenshot({ path: selectedScreenshot, animations: 'disabled' });
  await testInfo.attach('space-access-mobile-dark', { path: selectedScreenshot, contentType: 'image/png' });
  await create.click();

  const offer = page.getByRole('dialog', { name: 'Issue API token', exact: true });
  await expect(offer).toContainText('Issue a token for Library assistant.');
  await expect(creation).toBeHidden();
  await offer.screenshot({ path: path.join(output, 'issue-390-dark.png'), animations: 'disabled' });
  expect(calls).toHaveLength(1);
  expect(calls[0]).toMatchObject({ route: 'self.agents', request: { name: 'Library assistant', resources: [
    spaceGrant('team-research', ['manage', 'read', 'write']), spaceGrant('team-library', ['read']),
  ] } });
  await offer.getByRole('button', { name: 'Issue API token', exact: true }).click();
  const handoff = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(handoff).toBeVisible();
  expect(calls[1]).toMatchObject({ route: 'self.credentials', request: { agent_id: id(7), expires_in_days: 1 } });
  const token = handoff.getByLabel('One-time token', { exact: true });
  await expect(token).toHaveAttribute('type', 'password');
  await expect(token).toHaveValue('hm_test_only_713');
  await handoff.getByRole('button', { name: 'Show token', exact: true }).click({ timeout: playwrightTimeout(3000) });
  await expect(token).toHaveAttribute('type', 'text');
  await handoff.getByRole('button', { name: 'Copy token', exact: true }).click();
  await expect.poll(() => page.evaluate(() => window.demoTokenCopied)).toBe(true);
  await handoff.getByRole('button', { name: 'Hide token', exact: true }).click();
  await expect(token).toHaveAttribute('type', 'password');
  await expect(handoff.getByRole('button', { name: 'I have saved it', exact: true })).toBeEnabled();
  await handoff.screenshot({ path: path.join(output, 'token-handoff-390-dark.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(handoff).toBeHidden();
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value.includes('hm_test_only_713')))).toBe(false);

  await openForm(page, 'Create agent');
  await expect(creation.getByRole('radio', { name: 'Give access to all available spaces' })).toBeChecked();
  await creation.getByRole('textbox', { name: 'Agent name' }).fill('Unconnected assistant');
  await creation.getByRole('radio', { name: 'Choose spaces' }).click();
  await spaceSearch.fill('library');
  await page.getByRole('option', { name: 'team-library', exact: true }).click();
  await creation.getByRole('radio', { name: 'No access' }).click();
  await create.click();
  await expect(offer).toContainText('Issue a token for Unconnected assistant.');
  expect(calls[2]).toMatchObject({ route: 'self.agents', request: { name: 'Unconnected assistant', resources: [] } });
  await offer.getByRole('button', { name: 'Later', exact: true }).click();
  await expect(creation).toBeHidden();
  expect(calls).toHaveLength(3);

  const uncertain = [];
  const interruptCreation = route => {
    const body = route.request().postDataJSON();
    if (body.route !== 'self.agents') return route.fallback();
    uncertain.push(body);
    return uncertain.length === 1 ? route.fulfill({ status: 503, json: { error: 'control_state' } }) : route.fallback();
  };
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, interruptCreation);
  await openForm(page, 'Create agent');
  await creation.getByRole('textbox', { name: 'Agent name' }).fill('Personal assistant');
  await creation.getByRole('radio', { name: 'Choose spaces' }).click();
  await spaceSearch.fill('personal');
  await page.getByRole('option', { name: 'Personal space', exact: true }).click();
  await expect(creation.getByRole('combobox', { name: 'Access for Personal space' })).toBeVisible();
  await create.click();
  const retry = page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true });
  await expect(retry).toBeVisible();
  await expect(offer).toHaveCount(0);
  await retry.click();
  await expect(offer).toContainText('Issue a token for Personal assistant.');
  expect(uncertain).toHaveLength(2);
  expect(uncertain[0]).toEqual(uncertain[1]);
  expect(calls[3]).toMatchObject({ route: 'self.agents', request: { name: 'Personal assistant',
    resources: [spaceGrant('personal-opaque', ['read'])] } });
  const personalAgent = view.agents.find(agent => agent.display_name === 'Personal assistant');
  await offer.getByRole('button', { name: 'Issue API token', exact: true }).click();
  await expect(handoff).toBeVisible();
  expect(calls[4]).toMatchObject({ route: 'self.credentials', request: { agent_id: personalAgent.agent_id } });
  await handoff.getByRole('button', { name: 'I have saved it', exact: true }).click();
  await page.unroute(`${ORIGIN}/api/auth17/browser/access/actions`, interruptCreation);

  for (const [level, label, summary, notesLevel] of [
    ['write', 'Read + write', '2 spaces · Read + write access, 1 space · Read access', 'write'],
    ['manage', 'Read + write + manage', '1 space · Read + write + manage access, 2 spaces · Read access', 'read'],
  ]) {
    await page.getByRole('tabpanel', { name: 'Agents', exact: true })
      .getByRole('button', { name: 'Create agent', exact: true }).click();
    const name = `Bulk ${level} assistant`;
    await creation.getByRole('textbox', { name: 'Agent name' }).fill(name);
    await creation.getByRole('combobox', { name: 'Access level' }).click();
    await page.getByRole('option', { name: label, exact: true }).click();
    await expect(creation.getByRole('status')).toHaveText(summary);
    if (level === 'manage') {
      await expectManageNotice(creation);
      // Leaving Manage clears the explanation; choosing it again restores it.
      for (const [option, shown] of [['Read + write', false], [label, true]]) {
        await creation.getByRole('combobox', { name: 'Access level' }).click();
        await page.getByRole('option', { name: option, exact: true }).click();
        await expect(manageNotice(creation)).toHaveCount(shown ? 1 : 0);
      }
    } else await expect(manageNotice(creation)).toHaveCount(0);
    await creation.getByRole('button', { name: 'View included spaces' }).click();
    await expect(creation.getByRole('listitem')).toHaveText([
      `team-research · ${label}`, 'team-library · Read', `team-notes · ${notesLevel === 'write' ? label : 'Read'}`,
    ]);
    await creation.screenshot({ path: path.join(output, `bulk-${level}-390-dark.png`), animations: 'disabled' });
    await create.click();
    await expect(offer).toContainText(`Issue a token for ${name}.`);
    expect(calls.at(-1)).toMatchObject({ route: 'self.agents', request: { name, resources: [
      spaceGrant('team-research', resource(level)), spaceGrant('team-library', ['read']), spaceGrant('team-notes', resource(notesLevel)),
    ] } });
    await offer.getByRole('button', { name: 'Later', exact: true }).click();
    await expect(offer).toBeHidden();
  }
});

async function chooseAgent(page) {
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  const form = await openForm(page, 'Issue credential');
  await form.getByRole('combobox', { name: 'Agent', exact: true }).click();
  await page.getByRole('option', { name: 'Research assistant', exact: true }).click();
  return form;
}

test('one-time delivery excludes session switches and clears on acknowledgement', async ({ page }) => {
  await portal(page, 'admin', 'light');
  await openIdentity(page);
  const form = await chooseAgent(page);
  await page.route(`${ORIGIN}/api/auth17/browser/access`, route => route.fulfill({ status: 503, json: { error: 'control_state' } }));
  // R1-F2: this is a ledger session (no tenant in its view): the ceiling still scopes the credential, so the
  // form keeps it; an empty ceiling there would grant no access. The store case is proven separately below.
  await expect(form.getByRole('combobox', { name: 'Resource ceiling', exact: true })).toHaveCount(1);
  await expect(form.getByRole('checkbox')).toHaveCount(3);
  const issued = page.waitForRequest(`${ORIGIN}/api/auth17/browser/access/actions`);
  await form.getByRole('button', { name: 'Issue credential', exact: true }).click();
  expect((await issued).postDataJSON().request).toEqual({ agent_id: id(2), resource_ceiling: [], capability_flags: [], expires_at_utc: null });
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(delivery).toBeVisible();
  // The form closed before the one-time secret opened: two modals never stack. Counted in the DOM, since a
  // dialog under another modal leaves the accessibility tree and a role query would not see it.
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(1);
  await expect(page.locator('[data-slot="dialog-popup"]')).toContainText('Save this credential now');
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  // The dialog is modal: the only session control reachable while the secret shows is its own Sign out.
  await expect(page.getByRole('button', { name: 'Sign out', exact: true })).toHaveCount(1);
  await expect(delivery.getByRole('button', { name: 'Sign out', exact: true })).toBeEnabled();
  expect(await page.evaluate(() => [...Object.values(localStorage), ...Object.values(sessionStorage)].some(value => value.includes('hm_test_only_713')))).toBe(false);
  await delivery.getByRole('button', { name: 'I have saved it', exact: true }).click();
  await expect(delivery).toHaveCount(0);
  await expect(page.locator('#loginOverlay')).toHaveClass(/hidden/);
  await expect(page.locator('#logoutBtn')).toBeEnabled();
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value.includes('hm_test_only_713')))).toBe(false);
});

// #3290: an inventory over the response budget arrives reduced and marked `partial`. The screen stays, reads
// every grant page, and says what is left out with the design system's warning Banner instead of an error.
const IDENTITY_3290 = path.join(ROOT, '.artifacts/identity-3290');
fs.mkdirSync(IDENTITY_3290, { recursive: true });
const rightless = rows => rows.map(({ effective_rights, ...row }) => row);
const omitted = ['credentials', 'memberships', 'agents', 'users', 'groups'].map(collection => ({ collection, reduction: 'effective_rights_omitted' }));
for (const [viewport, theme] of [[views[0], 'light'], [views[0], 'dark'], [views[2], 'light']]) {
  test(`a reduced access inventory keeps the screen and says what is left out (${viewport.width} ${theme})`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const { view } = await portal(page, 'admin', theme);
    const grant = number => ({ grant_id: id(500 + number), recipient_kind: 'agent', recipient_id: id(2), resource_kind: 'space',
      resource_id: 'team-research', status: 'active', actions: ['read'] });
    const reads = [];
    await page.route(url => url.pathname === '/api/auth17/browser/access', route => {
      const after = new URL(route.request().url()).searchParams.get('grants_after');
      reads.push(after);
      if (after !== null) return route.fulfill({ json: after === id(501) ? { grants: [grant(2)], grants_next: id(502) } : { grants: [grant(3)], grants_next: null } });
      return route.fulfill({ json: { ...view, users: rightless(view.users), agents: rightless(view.agents), groups: rightless(view.groups),
        memberships: rightless(view.memberships), grants: [grant(1)],
        partial: { cap_bytes: 450000, reduced: [...omitted, { collection: 'grants', reduction: 'paged', returned: 1, total: 3, next: id(501) }] } } });
    });
    await openIdentity(page);
    const notice = page.locator('[data-slot="banner"][data-status="warning"]').filter({ hasText: 'This inventory is too large to show in full.' });
    await expect(notice).toHaveCount(1);
    await expect(notice).toContainText('Large access inventory');
    await expect(notice).toContainText('Effective rights are not listed on this screen');
    // Every grant page was read, so nothing about grants is reported missing.
    await expect(notice).not.toContainText('resource grants could be loaded');
    expect(reads).toEqual([null, id(501), id(502)]);
    await expect(page.getByText('requires recovery')).toHaveCount(0);
    await page.screenshot({ path: path.join(IDENTITY_3290, `notice-${viewport.width}-${theme}.png`), animations: 'disabled' });
    // The lists still render without the derived rights.
    await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
    await expect(page.getByText('Research assistant', { exact: true }).first()).toBeVisible();
    await page.getByRole('tab', { name: 'Groups', exact: true }).click();
    await expect(page.getByText('Research team', { exact: true }).first()).toBeVisible();
    await expect(notice).toHaveCount(1);
  });
}

// #3290 review R1-F1: an agent whose only access comes from a project grant keeps its space and its notes link in
// a reduced inventory. The drawer reads the agent's rights on demand; if that read fails, the space stays listed.
for (const onDemand of ['read', 'refused']) {
  test(`a reduced inventory keeps an agent's project-inherited space and its notes link (rights on demand: ${onDemand})`, async ({ page }) => {
    const { view } = await portal(page, 'manage', 'light', { store: true });
    const reduced = { ...view, users: rightless(view.users), agents: rightless(view.agents), groups: rightless(view.groups),
      memberships: rightless(view.memberships), spaces: [{ space_id: 'demo', actions: resource('manage'), incarnation: '2026-01-01T00:00:00.000000Z' }],
      space_projects: [{ binding_id: id(40), space_id: 'demo', project_id: id(4), status: 'active' }],
      grants: [{ grant_id: id(41), recipient_kind: 'agent', recipient_id: id(2), resource_kind: 'project', resource_id: id(4), status: 'active', actions: ['read'] }],
      partial: { cap_bytes: 450000, reduced: omitted } };
    const rightsReads = [];
    await page.route(url => url.pathname === '/api/auth17/browser/access', route => {
      const agent = new URL(route.request().url()).searchParams.get('agent_rights');
      if (agent === null) return route.fulfill({ json: reduced });
      rightsReads.push(agent);
      return onDemand === 'read' ? route.fulfill({ json: { agent_id: agent, effective_rights: [spaceGrant('demo', ['read'])] } })
        : route.fulfill({ status: 503, json: { error: 'control_state' } });
    });
    await page.route(/\/access\/agent-space\?/, route => route.fulfill({ json: { status: 'ok', space_id: 'demo', matching_total: 2, owner: '', notes: [], has_more: false, next_offset: null } }));
    await page.goto(`${ORIGIN}/#/account/agents`);
    await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
    const table = drawer.getByRole('table', { name: 'Agent space access', exact: true });
    await expect(table).toContainText('demo');
    await expect(table).toContainText('Project grant');
    await expect(table.getByRole('link', { name: 'Read this agent’s notes in demo', exact: true })).toBeVisible();
    await expect(table.getByText(onDemand === 'read' ? 'Read' : 'Not shown', { exact: true })).toBeVisible();
    await expect(table).toContainText('2 open notes');
    await expect(drawer.getByText('No space access')).toHaveCount(0);
    expect(rightsReads[0]).toBe(id(2));
    await drawer.screenshot({ path: path.join(IDENTITY_3290, `agent-drawer-rights-${onDemand}.png`), animations: 'disabled' });
  });
}

test('an unconfirmed mutation is retried explicitly with the identical prepared request', async ({ page }) => {
  await portal(page, 'admin', 'light');
  const requests = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) return route.fulfill({ status: 503, json: { error: 'control_state' } });
    if (requests.length === 2) return route.fulfill({ status: 429, body: '', headers: { 'Retry-After': '30' } });
    if (requests.length === 3) return route.fulfill({ status: 403, json: { error: 'step_up_required' } });
    return route.fulfill({ json: { status: 'committed', credential_id: id(8), secret: null } });
  });
  await openIdentity(page);
  const form = await chooseAgent(page);
  await form.getByRole('button', { name: 'Issue credential', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('requires recovery');
  // An unconfirmed result is not a refusal: the form closes and the page owns the explicit retry.
  await expect(form).toHaveCount(0);
  expect(requests).toHaveLength(1);
  await expect(page.locator('#logoutBtn')).toBeEnabled();
  const retry = page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true });
  // #3124: a rate-limited retry ran nothing, but the first attempt may have: the request stays unconfirmed.
  await retry.click();
  await expect(page.getByRole('alert')).toContainText('Too many requests were sent in a short time, so this request was not run. Try again in 30 seconds.');
  await expect(page.getByText(`Unconfirmed request ${requests[0].parent_request_id}.`, { exact: true })).toBeVisible();
  await expect(page.getByText(/was refused. Check current state/)).toHaveCount(0);
  await expect(retry).toBeEnabled();
  await retry.click();
  const stepUp = page.getByRole('dialog', { name: 'Confirm it is you', exact: true });
  await stepUp.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(page.getByText(/one-time secret is unavailable/)).toBeVisible();
  expect(requests).toEqual([requests[0], requests[0], requests[0], requests[0]]);
  await expect(page.getByRole('dialog', { name: 'Save this credential now' })).toHaveCount(0);
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => route.fulfill({ status: 503, json: { error: 'control_conflict' } }));
  const again = await chooseAgent(page);
  await again.getByRole('button', { name: 'Issue credential', exact: true }).click();
  await expect(page.getByRole('button', { name: 'I inspected current state; allow another request', exact: true })).toBeVisible();
  await page.getByRole('checkbox', { name: 'I understand the earlier operation may still complete', exact: true }).check();
  await page.getByRole('button', { name: 'I inspected current state; allow another request', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true })).toHaveCount(0);
});

test('typed user membership and association changes disclose revocation before submission', async ({ page }) => {
  await portal(page, 'admin', 'light');
  const requests = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: 'completed' } });
  });
  await openIdentity(page);
  async function choose(form, label, value) {
    await form.getByRole('combobox', { name: label, exact: true }).click();
    await page.getByRole('option', { name: value, exact: true }).click();
  }
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  // #2190: the group is the drawer's, so the form no longer asks for it; the request is unchanged.
  await page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true }).click();
  const membership = await openForm(page, 'Add member');
  await expect(membership.getByRole('combobox', { name: 'Group', exact: true })).toHaveCount(0);
  await choose(membership, 'Member type', 'User');
  await choose(membership, 'Member', 'owner@example.org');
  await membership.getByRole('textbox', { name: 'Purpose', exact: true }).fill('Explicit local user membership');
  await membership.getByRole('button', { name: 'Add member', exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({ route: 'members' });
  expect(requests[0].request).toEqual({ group_id: id(3), member_kind: 'user', member_id: id(1), expected_association_revision: null, purpose: 'Explicit local user membership' });
  // The drawer stays open on the group after the change; close it before moving to another tab.
  await expect(membership).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Research team', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Close group drawer', exact: true }).click();
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  const association = await openForm(page, 'Change agent association');
  await choose(association, 'Agent', 'Research assistant');
  await choose(association, 'New association', 'Standalone — detach');
  await association.getByRole('button', { name: 'Review change', exact: true }).click();
  // The form closes before the confirmation opens: one modal at a time (counted in the DOM, see above).
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(1);
  const confirmation = page.getByRole('dialog', { name: 'Change association', exact: true });
  await expect(confirmation).toContainText('Existing credentials and grants will lose access');
  await expect(confirmation.getByRole('button', { name: 'Confirm change', exact: true })).toBeDisabled();
  expect(requests).toHaveLength(1);
  await confirmation.getByRole('checkbox').check();
  await confirmation.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1]).toMatchObject({ route: 'reductions', request: { tag: 'association_change', agent_id: id(2), expected_association_revision: 1, new_kind: 'none', new_principal_id: null } });
});

// #2190: the group drawer sends the same requests as the former menus and tables (`reductions` for removing a member or
// the group, `members` for adding one), shows a refusal without closing, and never resends an unconfirmed request blindly.
for (const viewport of views) for (const theme of ['light', 'dark']) test(`#2190 a group drawer removes a member and deletes the group; refusal and uncertainty leave it open ${viewport.width} ${theme}`, async ({ page }) => {
  await page.setViewportSize(viewport);
  const state = await portal(page, 'admin', theme);
  state.view.users.push({ user_id: id(11), display_email: 'second@example.org', status: 'active', source: 'jit', directory_managed: false, effective_rights: [] });
  state.view.memberships.push({ membership_id: id(12), group_id: id(3), member_kind: 'user', member_id: id(11), status: 'active', source: 'local', effective_rights: [] });
  // #2263: in light runs a second group, listed after the deleted one and with no member, takes its place in the list;
  // dark runs keep the deleted group alone, so the list ends empty. Both focus targets are held at every width.
  const sibling = theme === 'light';
  if (sibling) state.view.groups.push({ group_id: id(13), display_name: 'Ops team', status: 'active', source: 'local', can_manage_members: true, effective_rights: [] });
  const requests = [];
  const outcomes = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON(); requests.push(body);
    const next = outcomes.shift();
    if (next) return route.fulfill(next);
    if (body.request.tag === 'membership_remove') state.view.memberships = state.view.memberships.filter(row => row.membership_id !== body.request.membership_id);
    if (body.request.tag === 'group_delete') {
      state.view.groups = state.view.groups.filter(row => row.group_id !== body.request.group_id);
      state.view.memberships = state.view.memberships.filter(row => row.group_id !== body.request.group_id);
    }
    return route.fulfill({ json: { status: 'completed' } });
  });
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  await page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Research team', exact: true });
  const members = drawer.getByRole('table', { name: 'Group members', exact: true });
  await expect(members.getByRole('row')).toHaveCount(3);
  const confirm = async title => {
    const dialog = page.getByRole('dialog', { name: title, exact: true });
    await dialog.getByRole('checkbox').check();
    await dialog.getByRole('button', { name: 'Confirm change', exact: true }).click();
    return dialog;
  };
  // A refusal stays on the confirmation and on the drawer; the person can cancel and the drawer is still open.
  outcomes.push({ status: 403, json: { error: 'control_authority' } });
  await rowAction(page, 'Group members', 'second@example.org in Research team', 'Remove membership…');
  const refused = await confirm('Remove membership');
  await expect(refused.getByRole('alert')).toContainText('does not authorize');
  await measureParts(page, DIALOG_PARTS, `product-dialog-${viewport.width}-${theme}.json`);
  if (viewport.width === 1440 && theme === 'light') await page.screenshot({ path: path.join(IDENTITY_2190, 'group-drawer-refused-1440-light.png'), animations: 'disabled' });
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ route: 'reductions', request: { tag: 'membership_remove', membership_id: id(12) } });
  await refused.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(refused).toHaveCount(0);
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole('alert')).toContainText('does not authorize');
  // #2263: the refusal is a DS danger Banner with its request line, never the red paragraph.
  const refusal = drawer.locator('[data-slot="banner"][data-status="danger"]');
  await expect(refusal).toHaveAttribute('role', 'alert');
  await expect(refusal).toContainText('does not authorize');
  await expect(refusal).toContainText(`Request ${requests[0].parent_request_id} was refused`);
  await expect(drawer.locator('.hm-shell-error')).toHaveCount(0);
  if (viewport.width === 1440 && theme === 'light') await page.screenshot({ path: path.join(IDENTITY_2190, 'group-drawer-refusal-banner-1440-light.png'), animations: 'disabled' });
  // The corrected attempt sends the same request and the member leaves the list.
  await rowAction(page, 'Group members', 'second@example.org in Research team', 'Remove membership…');
  await confirm('Remove membership');
  await expect(members).not.toContainText('second@example.org');
  // #2263: the removed row took its Actions button, which had focus; focus stays in the modal drawer, on the member
  // row now in its place, never on the page or on the group's row behind the drawer.
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
  await expect(members.getByRole('row', { name: 'owner@example.org in Research team, open details', exact: true })).toBeFocused();
  // The outcome is a DS Banner as well: success once the change is confirmed.
  await expect(drawer.locator('[data-slot="banner"][data-status="success"]')).toHaveText('Change confirmed. Current access has been refreshed.');
  expect(requests).toHaveLength(2);
  expect(requests[1].request).toEqual(requests[0].request);
  await expect(drawer).toBeVisible();
  // An unconfirmed deletion keeps today's behaviour: the drawer says so, another action is not sent, only the same request is retried.
  outcomes.push({ json: { status: 'pending' } });
  await drawer.getByRole('button', { name: 'Delete group', exact: true }).click();
  const deletion = page.getByRole('dialog', { name: 'Remove group', exact: true });
  await expect(deletion).toContainText('Both user and agent memberships lose inherited access');
  await deletion.getByRole('checkbox').check();
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(deletion).toHaveCount(0);
  expect(requests).toHaveLength(3);
  expect(requests[2]).toMatchObject({ route: 'reductions', request: { tag: 'group_delete', group_id: id(3) } });
  await expect(drawer).toBeVisible();
  await expect(drawer.getByText(/Unconfirmed request/)).toBeVisible();
  await expect(drawer.locator('[data-slot="banner"][data-status="warning"]').filter({ hasText: 'The operation is pending or requires recovery.' })).toHaveCount(1);
  await rowAction(page, 'Group members', 'owner@example.org in Research team', 'Remove membership…');
  const blocked = await confirm('Remove membership');
  await expect(blocked.getByRole('alert')).toContainText('A previous result is unconfirmed');
  expect(requests).toHaveLength(3);
  await blocked.getByRole('button', { name: 'Cancel', exact: true }).click();
  await drawer.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true }).click();
  await expect.poll(() => requests.length).toBe(4);
  expect(requests[3]).toEqual(requests[2]);
  // The deleted group leaves the list; its drawer closes with it.
  await expect(page.getByRole('dialog')).toHaveCount(0);
  // #2263: focus is moved on purpose to the groups list, never left on the page body: the row now in the deleted
  // group's place, else the list itself with its empty state.
  const groups = page.getByRole('group', { name: 'Groups list', exact: true });
  if (sibling) {
    const ops = groups.getByRole('row', { name: 'Ops team, open group', exact: true });
    await expect(ops).toBeFocused();
    // Still there once the drawer has left the page (after any exit transition and its own return of focus).
    await expect(page.locator('[data-slot="drawer-popup"]')).toHaveCount(0);
    await expect(ops).toBeFocused();
    await expect(groups.getByRole('row', { name: /Research team/ })).toHaveCount(0);
    // A group with no member and no access says so with its own empty states.
    await page.keyboard.press('Enter');
    const empty = page.getByRole('dialog', { name: 'Ops team', exact: true });
    await expect(empty.getByRole('heading', { name: 'No members yet', exact: true })).toBeVisible();
    await expect(empty.locator('[data-slot="empty-state"]').filter({ hasText: 'No members yet' })).toContainText('Add a user or an agent with Add member.');
    await expect(empty.getByRole('heading', { name: 'No access given', exact: true })).toBeVisible();
    await expect(empty.getByRole('table', { name: 'Group members', exact: true })).toHaveCount(0);
    await page.screenshot({ path: path.join(IDENTITY_2190, `group-drawer-empty-${viewport.width}-${theme}.png`), animations: 'disabled' });
    await page.keyboard.press('Escape');
    await expect(ops).toBeFocused();
  } else {
    await expect(page.getByRole('heading', { name: 'No groups', exact: true })).toBeVisible();
    await expect(groups).toBeFocused();
    await expect(page.locator('[data-slot="drawer-popup"]')).toHaveCount(0);
    await expect(groups).toBeFocused();
  }
}); // the six runs are the width and theme axes of the comparison record, not repeated assertions

for (const status of [400, 403]) test(`a ${status} refusal permits corrected requests and sign out`, async ({ page }) => {
  await portal(page, 'admin', 'light');
  const requests = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    requests.push(route.request().postDataJSON());
    return requests.length === 1 ? route.fulfill({ status, json: { error: status === 400 ? 'control_input' : 'control_authority' } })
      : route.fulfill({ json: { status: 'committed', agent_id: id(7) } });
  });
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  const creation = await openForm(page, 'Create agent');
  await creation.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Refused request');
  await creation.getByRole('button', { name: 'Create agent', exact: true }).click();
  // The refusal is shown in the still-open form, so the person corrects the same request.
  await expect(creation.getByRole('alert')).toContainText(status === 400 ? 'Check the fields' : 'current session does not authorize');
  await expect(creation.getByRole('textbox', { name: 'Agent name', exact: true })).toHaveValue('Refused request');
  await expect(page.getByText(/was refused. Check current state/)).toBeAttached();
  await expect(page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true })).toHaveCount(0);
  await creation.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Corrected request');
  await creation.getByRole('button', { name: 'Create agent', exact: true }).click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1].parent_request_id).not.toBe(requests[0].parent_request_id);
  expect(requests[1].request.display_name).toBe('Corrected request');
  await expect(creation).toHaveCount(0);
  await expect(page.locator('#logoutBtn')).toBeEnabled();
});

test('a pending reduction preserves its retry without trapping sign out', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await portal(page, 'admin', 'light');
  state.view.credentials.push({ credential_id: id(8), principal_id: id(2), expires_at_utc: state.view.expires_at_utc, revoked_at_utc: null, effective_rights: [] });
  const requests = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: { status: 'pending' } });
  });
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  await rowAction(page, 'Credentials', 'Research assistant credential', 'Revoke credential…');
  const confirmation = page.getByRole('dialog', { name: 'Revoke credential', exact: true });
  await confirmation.getByRole('checkbox').check();
  await confirmation.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(page.getByText(/completion is not confirmed/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true })).toBeVisible();
  // #1593: no operator mode is left or entered any more. The invariant is the same: leaving the
  // access console for Home and reopening it remounts the console and keeps the unconfirmed operation id.
  await expect(page.getByRole('button', { name: 'Rotate session', exact: true })).toHaveCount(0);
  const parent = requests[0].parent_request_id;
  await openNav(page, 'Home');
  await expect(page.locator('#dashPage')).toBeVisible();
  await openNav(page, 'Users & Groups');
  await expect(page.getByText(`Unconfirmed request ${parent}.`, { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  await page.screenshot({ path: '../../.artifacts/identity-713/pending-390-light.png', fullPage: true });
  // The remounted console keeps the operation id but not the request body: no blind retry, and sign out stays free.
  await expect(page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Menu', exact: true }).first().click();
  await page.locator('#logoutBtn').click();
  await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  expect(requests).toHaveLength(1);
});

test('sign out clears the active secret handoff', async ({ page }) => {
  await portal(page, 'admin', 'light');
  await openIdentity(page);
  const form = await chooseAgent(page);
  await form.getByRole('button', { name: 'Issue credential', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Save this credential now', exact: true })).toBeVisible();
  await page.getByRole('dialog', { name: 'Save this credential now', exact: true }).getByRole('button', { name: 'Sign out', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Save this credential now', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Users & Groups', exact: true })).toHaveCount(0);
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value.includes('hm_test_only_713')))).toBe(false);
});

test('self revocation explains a missing independent phase worker', async ({ page }) => {
  const state = await portal(page, 'read', 'light');
  state.view.delegated_reductions_available = false;
  state.view.credentials.push({ credential_id: id(8), principal_id: id(2), expires_at_utc: state.view.expires_at_utc, revoked_at_utc: null, effective_rights: [] });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  await expect(page.getByText('Ask an operator to revoke: an independent phase worker is required', { exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'API tokens', exact: true }).getByRole('button', { name: /^Actions for / })).toHaveCount(0);
});

// #1860: a bare 403 from the edge, and #3124: a 429 rate limit (empty body, from the WAF), ran nothing: each is a
// refusal and a new request can start at once. A 502, a network failure and a timeout have an unknown outcome:
// the request stays unconfirmed and only its identical retry is offered.
const edgeAnswers = [
  { name: 'an external WAF refusal', answer: route => route.fulfill({ status: 403, body: '' }), refusal: ['blocked before reaching Hivemind', 'firewall logs'] },
  { name: 'a WAF rate limit', answer: route => route.fulfill({ status: 429, body: '' }), refusal: ['Too many requests were sent in a short time, so this request was not run.', 'Wait a moment, then try again.'] },
  { name: 'a 502 answer', answer: route => route.fulfill({ status: 502, body: '' }) },
  { name: 'a network failure', answer: route => route.abort('failed') },
  { name: 'a timeout', answer: route => route.abort('timedout') },
];
for (const { name, answer, refusal } of edgeAnswers) test(`${name} ${refusal ? 'keeps self credential issuance available' : 'leaves self credential issuance unconfirmed'}`, async ({ page }) => {
  const { calls, view } = await portal(page, 'read', 'light', { store: true });
  const requests = [];
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) return answer(route);
    return route.fallback();
  });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  const form = await openForm(page, 'Issue API token');
  const issue = form.getByRole('button', { name: 'Issue API token', exact: true });
  const description = form.getByRole('textbox', { name: 'Description', exact: true });
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  const retry = page.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true });
  await description.fill('Reporting');
  await issue.click();
  if (refusal) {
    for (const text of refusal) await expect(form.getByRole('alert')).toContainText(text);
    await expect(form.getByRole('alert')).not.toContainText('Sign in again');
    await expect(form.getByRole('alert')).not.toContainText('could not be confirmed');
    // A rate limit asks for the same request later, never a corrected one.
    await expect(page.getByText(/was refused. Check current state/)).toHaveCount(name === 'a WAF rate limit' ? 0 : 1);
    await expect(description).toHaveValue('Reporting');
    await expect(issue).toBeEnabled();
    await expect(delivery).toHaveCount(0);
    await expect(page.getByText('Unconfirmed operation', { exact: true })).toHaveCount(0);
    await expect(retry).toHaveCount(0);
    expect(requests).toHaveLength(1);
    expect(calls).toHaveLength(0);
    expect(view.credentials).toHaveLength(0);
    await issue.click();
  } else {
    await expect(page.getByText('Unconfirmed operation', { exact: true })).toBeVisible();
    await expect(page.getByText(`Unconfirmed request ${requests[0].parent_request_id}.`, { exact: true })).toBeVisible();
    await expect(form).toHaveCount(0);
    expect(requests).toHaveLength(1);
    await retry.click();
  }
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  expect(requests).toHaveLength(2);
  expect(requests[0]).toMatchObject({ route: 'self.credentials', request: { agent_id: id(2), description: 'Reporting' } });
  // A refused request is corrected by a new one; an unconfirmed one is only retried identically.
  if (refusal) expect(requests[1].parent_request_id).not.toBe(requests[0].parent_request_id);
  else expect(requests[1].parent_request_id).toBe(requests[0].parent_request_id);
  expect(requests[1].request).toEqual(requests[0].request);
  expect(calls).toEqual([requests[1]]);
  expect(view.credentials).toHaveLength(1);
});

test('personal content follows bounded pages and identifies capacity errors', async ({ page }) => {
  await portal(page, 'read', 'light');
  const reads = [];
  await page.route(`${ORIGIN}/api/auth17/browser/personal-space/content`, route => {
    reads.push(route.request().postDataJSON());
    return reads.length > 2 ? route.fulfill({ status: 503, json: { error: 'control_capacity' } }) : route.fulfill({ json: {
      status: 'ok', space_id: 'personal-opaque', files: [{ filename: 'large.md', content: reads.length === 1 ? 'First fragment 🧠' : 'Last fragment', offset: reads.length === 1 ? 0 : 16, complete: reads.length !== 1 }],
      next_cursor: reads.length === 1 ? '0:16' : null,
    } });
  });
  await openIdentity(page, 'account');
  await page.getByRole('button', { name: 'Read personal Mid', exact: true }).click();
  await expect(page.getByText(/large.md — continued on the next page/)).toBeVisible();
  await page.getByRole('button', { name: 'Read next content page', exact: true }).click();
  await expect(page.getByText('large.md — from character 16', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Read next content page', exact: true })).toHaveCount(0);
  expect(reads).toEqual([{ tier: 'mid' }, { tier: 'mid', cursor: '0:16' }]);
  await page.getByRole('button', { name: 'Read personal Mid', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('exceeds the page capacity');
  await expect(page.getByRole('alert')).not.toContainText('current session does not authorize');
});

// #2744: the API returns `expires_at_utc: null` for a credential whose `not_after` is NULL, which the
// server never expires. `new Date(null)` is 1970, so such a token was labelled Expired. Each row is
// matched by its description, the only text that differs between rows of the operator table.
const credentialStates = [
  { credential_id: id(31), description: 'never expires', expires_at_utc: null, revoked_at_utc: null, expires: 'No expiry', state: 'Issued' },
  { credential_id: id(32), description: 'already past', expires_at_utc: '2020-01-01T00:00:00Z', revoked_at_utc: null, state: 'Expired' },
  { credential_id: id(33), description: 'still valid', expires_at_utc: '2099-08-10T12:30:00Z', revoked_at_utc: null, state: 'Issued' },
  { credential_id: id(34), description: 'revoked forever', expires_at_utc: null, revoked_at_utc: '2026-11-07T12:00:00Z', expires: 'No expiry', state: 'Revoked' },
];
for (const screen of ['account', 'identity']) test(`${screen} credential state treats a missing expiry as never expiring`, async ({ page }) => {
  const state = await portal(page, screen === 'identity' ? 'admin' : 'read', 'light', { store: screen === 'account' });
  state.view.credentials.push(...credentialStates.map(({ expires, state: _, ...row }) => ({ ...row, principal_id: id(2), effective_rights: [] })));
  await openIdentity(page, screen);
  let table;
  if (screen === 'account') {
    await page.getByRole('tab', { name: 'Agents', exact: true }).click();
    await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
    table = page.getByRole('dialog', { name: 'Research assistant', exact: true }).getByRole('table', { name: 'API tokens', exact: true });
  } else {
    await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
    table = page.getByRole('table', { name: 'Credentials', exact: true });
  }
  for (const row of credentialStates) {
    const cells = table.getByRole('row').filter({ hasText: row.description }).getByRole('cell');
    // Columns: credential, Expires, State; the operator table appends its authority note to Issued.
    if (row.expires) await expect(cells.nth(1)).toHaveText(row.expires);
    else await expect(cells.nth(1)).not.toHaveText(/No expiry|—/);
    await expect(cells.nth(2)).toHaveText(row.state === 'Issued' && screen === 'identity' ? 'Issued — current authority still applies' : row.state);
  }
});

// Preserve the operator issuance path separately from Account token issuance.
test('the one-time secret is cleared when the page is hidden', async ({ page }) => {
  await portal(page, 'admin', 'light');
  await openIdentity(page);
  const form = await chooseAgent(page);
  await form.getByRole('button', { name: 'Issue credential', exact: true }).click();
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(delivery).toHaveCount(0);
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value.includes('hm_test_only_713')))).toBe(false);
});

// #1740: hiding the page clears an undelivered one-time secret (no existing case drove the visibility guard).
test('Account agent drawer CRUD keeps the token secret one-time and scoped', async ({ page }) => {
  // The intercepted Portal uses HTTP, where Chromium does not expose the Clipboard API.
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: {
      writeText: async value => { window.copiedAgentId = value; },
    } });
  });
  const state = await portal(page, 'read', 'light', { store: true });
  state.view.users[0].display_name = 'Camille Durand';
  state.view.users.push({ user_id: id(91), display_email: 'creator@example.org', status: 'active', effective_rights: [] });
  state.view.agents[0].creator = { kind: 'user', user_id: id(91) };
  state.view.agents.unshift({ ...state.view.agents[0], agent_id: id(12), display_name: 'Other assistant', status: 'suspended' });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
  await expect(drawer).not.toContainText(/Administrative creator|owner@example.org|creator@example.org|Current rights/);
  await drawer.getByRole('button', { name: 'Open owner: Camille Durand', exact: true }).press('Enter');
  await expect(drawer.getByRole('heading', { name: 'Camille Durand', exact: true })).toBeVisible();
  await expect(drawer).toContainText(id(1));
  await expect(drawer).not.toContainText(/owner@example.org|creator@example.org/);
  await drawer.getByRole('button', { name: 'Back to agent', exact: true }).click();
  await expect(drawer).toBeFocused();
  const copyAgentId = drawer.getByRole('button', { name: 'Copy agent ID', exact: true });
  await expect(copyAgentId).toBeVisible();
  await copyAgentId.focus();
  await expect(copyAgentId).toBeFocused();
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => window.copiedAgentId)).toBe(id(2));
  const form = await openForm(page, 'Issue API token');
  await expect(form).toContainText('Research assistant');
  const description = 'Nightly <reports> import';
  const descriptionInput = form.getByRole('textbox', { name: 'Description', exact: true });
  await expect(descriptionInput).toHaveAttribute('maxlength', '256');
  await descriptionInput.fill(`  ${description}  `);
  const duration = form.getByRole('combobox', { name: 'Duration', exact: true });
  const customDays = form.getByRole('spinbutton', { name: 'Number of days', exact: true });
  const issue = form.getByRole('button', { name: 'Issue API token', exact: true });
  await expect(duration).toHaveText('1 day');
  await expect(customDays).toHaveCount(0);
  await duration.click();
  await expect(page.getByRole('option')).toHaveText(['1 day', '7 days', '30 days', '90 days', '365 days', 'Custom']);
  await page.getByRole('option', { name: 'Custom', exact: true }).click();
  await expect(customDays).toBeVisible();
  await customDays.fill('366');
  await issue.click();
  await expect(form).toBeVisible();
  expect(state.calls).toHaveLength(0);
  await customDays.fill('45');
  await issue.click();
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(delivery).toHaveCount(0);
  expect(await page.locator('input').evaluateAll(nodes => nodes.some(node => node.value.includes('hm_test_only_713')))).toBe(false);
  expect(state.calls).toHaveLength(1);
  expect(state.calls[0]).toMatchObject({ route: 'self.credentials', request: { agent_id: id(2), resources: [], flags: [], expires_in_days: 45, description } });
  const tokens = page.getByRole('table', { name: 'API tokens', exact: true });
  await expect(tokens).toContainText('00000008');
  await expect(tokens.getByText(description, { exact: true })).toBeVisible();
  await tokens.getByRole('row', { name: /00000008, open details/ }).getByRole('cell').first().click();
  await expect(drawer).toContainText(id(8));
  await expect(drawer.getByText(description, { exact: true })).toBeVisible();
  await expect(drawer).not.toContainText('Effective rights');
  await drawer.getByRole('button', { name: 'Back to agent', exact: true }).click();
  await page.getByRole('button', { name: 'Close agent drawer', exact: true }).click();
  await page.getByRole('button', { name: 'Manage Other assistant', exact: true }).click();
  await expect(tokens).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Issue API token', exact: true })).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole('tab', { name: 'Personal space', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('dialog', { name: 'Other assistant', exact: true })).toHaveCount(0);
  await page.goForward();
  await expect(page.getByRole('tab', { name: 'Agents', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('dialog', { name: 'Other assistant', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  const rename = await openForm(page, 'Rename agent');
  await expect(rename).toContainText('Renaming can interrupt this agent’s in-progress and queued requests.');
  const name = rename.getByRole('textbox', { name: 'Agent name', exact: true });
  await expect(name).toHaveValue('Research assistant');
  // #2759: a name that reads as an e-mail address or hides characters is refused on the field, before sending.
  for (const refused of ['research@example.org', 'research\uFF20example.org', 'Research\u202Eevil', 'Re\u200Bsearch']) {
    await name.fill(refused);
    await expect(name).toHaveAttribute('aria-invalid', 'true');
    await expect(rename).toContainText('Names can’t contain @ or invisible characters.');
    await expect(rename.getByRole('button', { name: 'Save name', exact: true })).toBeDisabled();
  }
  await name.fill('Research agent');
  await expect(name).not.toHaveAttribute('aria-invalid', 'true');
  await rename.getByRole('button', { name: 'Save name', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toBeVisible();
  expect(state.calls[1]).toMatchObject({ route: 'self.agents.rename', request: { agent_id: id(2), expected_revision: 1, name: 'Research agent' } });
  await expect(tokens).toContainText('00000008');
  await rowAction(page, 'API tokens', 'API token …00000008', 'Revoke API token…');
  const revoke = page.getByRole('dialog', { name: 'Revoke API token', exact: true });
  await revoke.getByRole('checkbox').check();
  await revoke.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(tokens).toContainText('Revoked');
  expect(state.calls[2]).toMatchObject({ route: 'self.revocations', request: { credential_id: id(8) } });
  const deletion = await openForm(page, 'Delete agent');
  await expect(deletion).toContainText('Its API tokens, OAuth access and grants will be revoked.');
  const confirm = deletion.getByRole('button', { name: 'Confirm change', exact: true });
  await expect(confirm).toBeDisabled();
  await deletion.getByRole('checkbox').check();
  state.auth.requireAgentDeleteStepUp = true;
  await confirm.click();
  const stepUp = page.getByRole('dialog', { name: 'Confirm it is you', exact: true });
  await expect(stepUp).toContainText('Delete an agent needs a recent confirmation');
  await stepUp.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(deletion).toBeVisible();
  await expect(deletion).toContainText('Confirm your identity to continue');
  expect(state.calls).toHaveLength(4);
  state.auth.requireAgentDeleteStepUp = false;
  await confirm.click();
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toHaveCount(0);
  await expect(page.getByRole('table', { name: 'Agents', exact: true })).not.toContainText('Research agent');
  expect(state.calls[4]).toMatchObject({ route: 'self.agents.delete', request: { agent_id: id(2), expected_revision: 2 } });
  expect(state.calls[4].parent_request_id).not.toBe(state.calls[3].parent_request_id);
});

const spaceIncarnation = '2026-11-02T20:00:00.000000Z';
const inspectionNotes = [{ filename: 'existing.md', agent: 'Earlier name', timestamp: spaceIncarnation,
  category: 'observation', tags: [], content: 'A live note from this agent' }, { filename: 'older.md', agent: 'Earlier name',
  timestamp: spaceIncarnation, category: 'observation', tags: [], content: 'An older note from this agent' }];

async function openAgentSpaces(page, theme) {
  const state = await portal(page, 'manage', theme, { store: true });
  state.view.spaces = [['demo', 'manage'], ['library', 'write'], ['research', 'read']]
    .map(([space_id, role]) => ({ space_id, actions: resource(role), incarnation: spaceIncarnation }));
  state.view.agents[0].effective_rights = [spaceGrant('demo', resource('manage')), spaceGrant('research', resource('read'))];
  state.view.grants = state.view.agents[0].effective_rights.map((right, index) => ({ ...right,
    grant_id: id(30 + index), recipient_kind: 'agent', recipient_id: id(2), status: 'active' }));
  await page.route(/\/access\/agent-space\?/, route => {
    const params = new URL(route.request().url()).searchParams;
    const space = params.get('space'), limit = Number(params.get('limit')), offset = Number(params.get('offset'));
    expect(params.get('agent')).toBe(id(2));
    const notes = space === 'demo' ? inspectionNotes : [];
    const data = { status: 'ok', space_id: space, matching_total: notes.length };
    const next = offset + 1 < notes.length ? offset + 1 : null;
    // #2810: the server names an owner for a personal space only ('research' stands for one here).
    return route.fulfill({ json: limit === 0 ? { ...data, ...(space === 'research' ? { owner: 'Camille Durand' } : {}) }
      : { ...data, agent_name: 'Research assistant', notes: notes.slice(offset, offset + 1), has_more: next !== null, next_offset: next } });
  });
  await page.goto(`${ORIGIN}/#/account/agents`);
  const agents = page.getByRole('table', { name: 'Agents', exact: true });
  await expect(agents).toContainText('Read 1');
  await expect(agents).toContainText('Read + write 0');
  await expect(agents).toContainText('Manage 1');
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
  const list = drawer.getByRole('table', { name: 'Agent space access', exact: true });
  await expect(list.getByRole('row', { name: /demo/ })).not.toContainText('Owner');
  await expect(list.getByRole('row', { name: /research/ }).locator('.hm-spaces-owner')).toHaveText('Camille Durand');
  await expect(list.getByRole('row', { name: /research/ }).locator('.hm-spaces-owner [data-slot="avatar"]')).toBeVisible();
  await expect(list.getByRole('row', { name: /demo/ })).toContainText('2 open notes');
  await expect(list.getByRole('row', { name: /research/ })).toContainText('0 open notes');
  return { ...state, drawer, list, agents };
}

test('Account agent space access adds, edits, removes and opens a scoped SHORT reader', async ({ page }) => {
  const { calls, drawer, list, agents } = await openAgentSpaces(page, 'light');
  const add = await openForm(page, 'Add space');
  await add.getByRole('combobox', { name: 'Space', exact: true }).click();
  await page.getByRole('option', { name: 'library', exact: true }).click();
  await add.getByRole('button', { name: 'Grant access', exact: true }).click();
  await expect(list.getByRole('row', { name: /library/ })).toContainText('Read');
  expect(calls[0]).toMatchObject({ route: 'self.agents.space-grant', request: { agent_id: id(2), expected_revision: 1,
    space_id: 'library', space_incarnation: spaceIncarnation, previous_level: null, level: 'read' } });

  await rowAction(page, 'Agent space access', 'library', 'Change privilege…');
  const edit = page.getByRole('dialog', { name: 'Change space privilege', exact: true });
  await edit.getByRole('combobox', { name: 'Privilege', exact: true }).click();
  await expect(page.getByRole('option', { name: 'Manage', exact: true })).toHaveCount(0);
  await page.getByRole('option', { name: 'Read + write', exact: true }).click();
  await edit.getByRole('button', { name: 'Save privilege', exact: true }).click();
  await expect(list.getByRole('row', { name: /library/ })).toContainText('Read + write');
  expect(calls[1].request).toMatchObject({ previous_level: 'read', level: 'write' });

  await rowAction(page, 'Agent space access', 'library', 'Remove grant…');
  const removal = page.getByRole('dialog', { name: 'Remove space grant', exact: true });
  const confirm = removal.getByRole('button', { name: 'Confirm change', exact: true });
  await expect(confirm).toBeDisabled();
  await removal.getByRole('checkbox').check();
  await confirm.click();
  await expect(list.getByRole('row', { name: /library/ })).toHaveCount(0);
  expect(calls[2].request).toMatchObject({ previous_level: 'write', level: null });

  await drawer.getByRole('link', { name: 'Read this agent’s notes in demo', exact: true }).click();
  const scoped = `${ORIGIN}/#/spaces/demo/memory/short?agent=${id(2)}`;
  await expect(page).toHaveURL(scoped);
  await expect(page.getByText('Notes by Research assistant', { exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'Live notes', exact: true })).toContainText('A live note from this agent');
  await page.getByRole('button', { name: 'Next notes', exact: true }).click();
  await expect(page.getByText('An older note from this agent')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Next notes', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Previous notes', exact: true }).click();
  await expect(page.getByText('A live note from this agent')).toBeVisible();
  await page.getByRole('button', { name: 'Show all agents', exact: true }).click();
  await expect(page).toHaveURL(`${ORIGIN}/#/spaces/demo/memory/short`);
  await expect(page.getByText('A live note from this agent')).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(scoped);
  await expect(page.getByText('A live note from this agent')).toBeVisible();
  await page.goBack();
  await expect(agents).toContainText('Read + write 0');
});

// #2255: the DS Drawer and Dialog play their transition only while they stay mounted and `open` changes: mounted already open they
// jump in (no starting style), unmounted on close they vanish (no ending style on a node that is still attached). This records, from the
// page and from before it loads, every drawer or dialog popup that is added (with the DS starting style or not), and what each one
// still holds when it takes the ending style. It does not depend on the CSS, so it holds with reduced motion on or off.
const OVERLAY_POPUP = '[data-slot="drawer-popup"], [data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]';
async function watchOverlays(page) {
  await page.addInitScript(selector => {
    const describe = popup => ({ kind: popup.dataset.slot.replace('-popup', ''), title: popup.querySelector('[data-slot$="-header"] h2')?.textContent ?? '' });
    const log = window.__overlays = { mounts: [], endings: [], removals: [] };
    const seen = new WeakSet();
    const popups = node => node.nodeType === 1 ? [...(node.matches(selector) ? [node] : []), ...node.querySelectorAll(selector)] : [];
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) for (const popup of popups(node)) if (!seen.has(popup)) {
          seen.add(popup); log.mounts.push({ ...describe(popup), starting: popup.hasAttribute('data-starting-style') });
        }
        for (const node of record.removedNodes) for (const popup of popups(node)) log.removals.push(describe(popup));
        if (record.type === 'attributes' && record.target.matches(selector) && record.target.hasAttribute('data-ending-style')) {
          log.endings.push({ ...describe(record.target), attached: record.target.isConnected, text: record.target.textContent });
        }
      }
    }).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-ending-style'] });
  }, OVERLAY_POPUP);
}
// What happened since the last call: the log is read and emptied.
const overlayLog = page => page.evaluate(() => {
  const log = window.__overlays; const copy = { mounts: [...log.mounts], endings: [...log.endings], removals: [...log.removals] };
  log.mounts.length = log.endings.length = log.removals.length = 0; return copy;
});
// Every popup of that kind was mounted closed and opened (the starting style), never added already open.
const openedWithTransition = (log, ...popups) => expect(log.mounts).toEqual(popups.map(([kind, title]) => ({ kind, title, starting: true })));
// It took the ending style while still attached, with its content, and was removed afterwards.
const closedWithTransition = (log, kind, title, ...content) => {
  const ending = log.endings.filter(item => item.kind === kind && item.title === title);
  expect(ending, `${kind} ${title} must take the DS ending style`).not.toHaveLength(0);
  for (const item of ending) { expect(item.attached).toBe(true); for (const text of content) expect(item.text).toContain(text); }
  expect(log.removals.filter(item => item.kind === kind && item.title === title)).not.toHaveLength(0);
};

// The one-time credential dialog, once it is cleared: it still fades (title, explanation) but never keeps the token, in the page or in the DOM.
const leftWithoutToken = (log, secret) => {
  closedWithTransition(log, 'dialog', 'Save this credential now', 'This token is shown once');
  for (const item of log.endings.filter(entry => entry.title === 'Save this credential now')) expect(item.text).not.toContain(secret);
};

// #2255: the group drawer and the confirmation it hosts slide and fade like the DS stories; leaving by Escape, by Close or by deleting
// the group plays the exit with the content that was shown, and a drawer is never added already open.
for (const reducedMotion of ['no-preference', 'reduce']) test(`#2255 the group drawer and its confirmation play the DS transition, content kept while they leave (${reducedMotion})`, async ({ page }) => {
  await page.emulateMedia({ reducedMotion });
  await watchOverlays(page);
  const state = await portal(page, 'admin', 'light');
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON();
    if (body.request.tag === 'group_delete') { state.view.groups = []; state.view.memberships = []; }
    return route.fulfill({ json: { status: 'completed' } });
  });
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  const row = page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true });
  const drawer = page.getByRole('dialog', { name: 'Research team', exact: true });
  await overlayLog(page);
  for (const leave of ['Escape', 'Close']) {
    await row.click();
    await expect(drawer.getByRole('table', { name: 'Group members', exact: true })).toBeVisible();
    openedWithTransition(await overlayLog(page), ['drawer', 'Research team']);
    if (leave === 'Escape') await page.keyboard.press('Escape');
    else await drawer.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(drawer).toHaveCount(0);
    closedWithTransition(await overlayLog(page), 'drawer', 'Research team', 'Group ID', 'Access given by this group', 'owner@example.org');
    // The drawer returns focus to the row that opened it.
    await expect(row).toBeFocused();
  }
  // Leaving while a member's details are open: the drawer clears them as it closes, but keeps showing them while it slides out.
  await row.click();
  await drawer.getByRole('table', { name: 'Group members', exact: true }).getByRole('row', { name: 'owner@example.org in Research team, open details', exact: true }).click();
  await expect(drawer.getByRole('button', { name: 'Back to group', exact: true })).toBeVisible();
  await overlayLog(page);
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'drawer', 'Research team', 'Back to group', 'Membership ID');
  await row.click();
  await expect(drawer).toBeVisible();
  await overlayLog(page);
  await drawer.getByRole('button', { name: 'Delete group', exact: true }).click();
  const deletion = page.getByRole('dialog', { name: 'Remove group', exact: true });
  await expect(deletion).toBeVisible();
  openedWithTransition(await overlayLog(page), ['dialog', 'Remove group']);
  await deletion.getByRole('checkbox').check();
  // Working in the confirmation is not an outside press of the drawer under it: the drawer does not start to leave. Nested in the
  // drawer, the confirmation draws no second backdrop (hosted beside it, it would blur the page again).
  expect((await overlayLog(page)).endings).toEqual([]);
  await expect(page.locator('[data-slot="dialog-backdrop"]')).toHaveCount(0);
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'No groups', exact: true })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  // Once the deletion commits, the confirmation and the drawer each play their exit, still holding what they showed.
  const left = await overlayLog(page);
  closedWithTransition(left, 'dialog', 'Remove group', 'Both user and agent memberships lose inherited access');
  // The members leave the inventory with the group, yet the drawer slides out with the list it showed.
  closedWithTransition(left, 'drawer', 'Research team', 'Group ID', 'Access given by this group', 'owner@example.org');
  expect(left.endings.filter(item => item.kind === 'drawer').every(item => !item.text.includes('No members yet'))).toBe(true);
});

// #2255: the Account agent drawer, the dialogs it opens (rename, change a privilege, confirm a deletion) and the token dialog offered for a
// new agent stay mounted and open on `open`; each opening starts from a fresh form, and each exit keeps the content.
test('#2255 the Account agent drawer and its dialogs play the DS transition, fresh at each opening', async ({ page }) => {
  await watchOverlays(page);
  const state = await openAgentSpaces(page, 'light');
  const { drawer } = state;
  openedWithTransition(await overlayLog(page), ['drawer', 'Research assistant']);
  // Rename agent: typed text and a refusal do not survive a cancelled opening.
  await drawer.getByRole('button', { name: 'Rename agent', exact: true }).click();
  const rename = page.getByRole('dialog', { name: 'Rename agent', exact: true });
  await expect(rename).toBeVisible();
  openedWithTransition(await overlayLog(page), ['dialog', 'Rename agent']);
  await rename.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Draft that is cancelled');
  await rename.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(rename).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'dialog', 'Rename agent', 'Renaming can interrupt this agent’s in-progress and queued requests');
  await drawer.getByRole('button', { name: 'Rename agent', exact: true }).click();
  await expect(rename.getByRole('textbox', { name: 'Agent name', exact: true })).toHaveValue('Research assistant');
  openedWithTransition(await overlayLog(page), ['dialog', 'Rename agent']);
  await rename.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Research agent');
  await rename.getByRole('button', { name: 'Save name', exact: true }).click();
  await expect(rename).toHaveCount(0);
  expect(state.calls.at(-1)).toMatchObject({ route: 'self.agents.rename', request: { agent_id: id(2), expected_revision: 1, name: 'Research agent' } });
  closedWithTransition(await overlayLog(page), 'dialog', 'Rename agent');
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toBeVisible();
  // Change space privilege, from a row menu.
  await rowAction(page, 'Agent space access', 'demo', 'Change privilege…');
  const change = page.getByRole('dialog', { name: 'Change space privilege', exact: true });
  await expect(change).toBeVisible();
  openedWithTransition(await overlayLog(page), ['dialog', 'Change space privilege']);
  await change.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(change).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'dialog', 'Change space privilege', 'Change the direct grant on demo');
  // The one-time credential dialog of the drawer's host: issued from the drawer, it opens on `open`, and leaves without the token at once.
  await overlayLog(page);
  const issuing = await openForm(page, 'Issue API token');
  openedWithTransition(await overlayLog(page), ['dialog', 'Issue API token']);
  await issuing.getByRole('button', { name: 'Issue API token', exact: true }).click();
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  expect((await overlayLog(page)).mounts.at(-1)).toEqual({ kind: 'dialog', title: 'Save this credential now', starting: true });
  await delivery.getByRole('button', { name: 'I have saved it', exact: true }).click();
  await expect(delivery).toHaveCount(0);
  leftWithoutToken(await overlayLog(page), 'hm_test_only_713');
  // Escape closes the drawer: it slides out holding its sections, not an emptied shell.
  await overlayLog(page);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'drawer', 'Research agent', 'Space access', 'API tokens', 'Agent ID');
  // ... and keeps showing the owner's details it was on when it closes (the drawer clears them as it closes).
  await page.getByRole('button', { name: 'Manage Research agent', exact: true }).click();
  const renamed = page.getByRole('dialog', { name: 'Research agent', exact: true });
  await renamed.getByRole('button', { name: 'Open owner: Your account', exact: true }).click();
  await expect(renamed.getByRole('button', { name: 'Back to agent', exact: true })).toBeVisible();
  await overlayLog(page);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'drawer', 'Research agent', 'Back to agent', 'User ID');
  // A confirmation hosted by the drawer leaves with it when the agent is deleted.
  await page.getByRole('button', { name: 'Manage Research agent', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Research agent', exact: true })).toBeVisible();
  await overlayLog(page);
  await page.getByRole('button', { name: 'Delete agent', exact: true }).click();
  const deletion = page.getByRole('dialog', { name: 'Delete agent', exact: true });
  await expect(deletion).toBeVisible();
  openedWithTransition(await overlayLog(page), ['dialog', 'Delete agent']);
  await deletion.getByRole('checkbox').check();
  expect((await overlayLog(page)).endings).toEqual([]);
  await expect(page.locator('[data-slot="dialog-backdrop"]')).toHaveCount(0);
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const left = await overlayLog(page);
  // Its row and the button that opened the drawer are gone with it: focus is moved on purpose to a control of the screen, not left on <body>.
  await expect.poll(() => page.evaluate(() => { const node = document.activeElement; return !!node && node !== document.body && !!node.closest('.hm-identity-access'); })).toBe(true);
  closedWithTransition(left, 'dialog', 'Delete agent', 'Permanently delete Research agent');
  closedWithTransition(left, 'drawer', 'Research agent', 'Space access');
});

// #2282 (gate step 3.2): the keyboard focus never falls to the page. After a new name is saved the dialog closes while "Rename agent" is
// still disabled by the request, so the focus return finds nothing; after a deleted agent its row and button are gone with it.
for (const reducedMotion of ['no-preference', 'reduce']) test(`#2282 focus stays on a visible target after an agent is renamed and after it is deleted (${reducedMotion})`, async ({ page }) => {
  await page.emulateMedia({ reducedMotion });
  const state = await portal(page, 'manage', 'light', { store: true });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
  await expect(drawer).toBeVisible();
  const inDrawer = () => page.evaluate(() => { const node = document.activeElement; return !!node && node !== document.body && !!node.closest('[data-slot="drawer-popup"]'); });
  const onScreen = () => page.evaluate(() => { const node = document.activeElement; return !!node && node !== document.body && !!node.closest('.hm-identity-access, [data-slot="drawer-popup"]'); });
  // Saved with the keyboard, with the pointer, then with a slow refresh: focus is in the drawer, never on the page, and stays there once the refresh is over.
  // Cancelled: unchanged, back on "Rename agent" itself.
  await drawer.getByRole('button', { name: 'Rename agent', exact: true }).click();
  const form = page.getByRole('dialog', { name: 'Rename agent', exact: true });
  // Cancel after the opening fade completes so the dialog plays its full exit transition.
  await expect(form).toHaveCSS('opacity', '1');
  await form.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(form).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Rename agent', exact: true })).toBeFocused();
  // Hold the final refresh until focus has recovered while Rename agent is disabled.
  const refreshed = Promise.withResolvers();
  const refreshStarted = Promise.withResolvers();
  for (const how of ['keyboard', 'pointer', 'slow refresh']) {
    const rename = drawer.getByRole('button', { name: 'Rename agent', exact: true });
    await rename.click();
    const save = page.getByRole('dialog', { name: 'Rename agent', exact: true }).getByRole('button', { name: 'Save name', exact: true });
    if (how === 'slow refresh') {
      await page.route(`${ORIGIN}/api/auth17/browser/access`, async route => {
        refreshStarted.resolve();
        await refreshed.promise;
        await route.fallback();
      }, { times: 1 });
    }
    try {
      if (how === 'keyboard') { await save.focus(); await page.keyboard.press('Enter'); } else await save.click();
      await expect(page.getByRole('dialog', { name: 'Rename agent', exact: true })).toHaveCount(0);
      if (how === 'slow refresh') {
        await refreshStarted.promise;
        await expect(rename).toBeDisabled();
        await expect(drawer).toBeFocused();
      }
      await expect.poll(inDrawer).toBe(true);
    } finally {
      if (how === 'slow refresh') refreshed.resolve();
    }
    // The next request is built from the refreshed agent: wait until the screen has released its lock.
    await expect(rename).toBeEnabled();
    await expect.poll(inDrawer).toBe(true);
  }
  expect(state.calls.filter(call => call.route === 'self.agents.rename')).toHaveLength(3);
  // Deleted with the keyboard: once the drawer has gone, focus is on a control of the screen.
  const deleteButton = drawer.getByRole('button', { name: 'Delete agent', exact: true });
  await deleteButton.focus(); await page.keyboard.press('Enter');
  const deletion = page.getByRole('dialog', { name: 'Delete agent', exact: true });
  await deletion.getByRole('checkbox').focus(); await page.keyboard.press('Space');
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).focus(); await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect.poll(onScreen).toBe(true);
});

test('#2255 the token dialog offered for a new Account agent and the Create agent and Issue credential dialogs open on `open`', async ({ page }) => {
  await watchOverlays(page);
  await portal(page, 'read', 'light', { store: true });
  await openIdentity(page, 'account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  const createAgent = page.getByRole('tabpanel', { name: 'Agents', exact: true })
    .getByRole('button', { name: 'Create agent', exact: true });
  const create = page.getByRole('dialog', { name: 'Create agent', exact: true });
  const dialogs = page.locator('[data-slot="dialog-popup"]');
  await overlayLog(page);
  await createAgent.click();
  await expect(create).toBeVisible();
  openedWithTransition(await overlayLog(page), ['dialog', 'Create agent']);
  await create.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Nightly import');
  await create.getByRole('button', { name: 'Create agent', exact: true }).click();
  const token = page.getByRole('dialog', { name: 'Issue API token', exact: true });
  await expect(token).toContainText('Agent created. Issue a token for Nightly import.');
  // The token dialog follows the creation dialog: mounted closed and opened, then left with its text.
  const created = await overlayLog(page);
  expect(created.mounts.at(-1)).toEqual({ kind: 'dialog', title: 'Issue API token', starting: true });
  await token.getByRole('button', { name: 'Later', exact: true }).click();
  // Create agent can still be mounted when the token dialog finishes closing.
  // Wait for both exits before opening a fresh form.
  await expect(dialogs).toHaveCount(0);
  closedWithTransition(await overlayLog(page), 'dialog', 'Issue API token', 'Agent created. Issue a token for Nightly import.');
  // Issuing from that dialog (no drawer open: the screen's host) hands the token over in the one-time credential dialog.
  await createAgent.click();
  await create.getByRole('textbox', { name: 'Agent name', exact: true }).fill('Second import');
  await create.getByRole('button', { name: 'Create agent', exact: true }).click();
  const offer = page.getByRole('dialog', { name: 'Issue API token', exact: true });
  await expect(offer).toContainText('Issue a token for Second import.');
  await overlayLog(page);
  await offer.getByRole('button', { name: 'Issue API token', exact: true }).click();
  const delivery = page.getByRole('dialog', { name: 'Save this credential now', exact: true });
  await expect(delivery.getByLabel('One-time token', { exact: true })).toHaveValue('hm_test_only_713');
  expect((await overlayLog(page)).mounts.at(-1)).toEqual({ kind: 'dialog', title: 'Save this credential now', starting: true });
  await page.keyboard.press('Escape');
  await expect(dialogs).toHaveCount(0);
  leftWithoutToken(await overlayLog(page), 'hm_test_only_713');
});

test('#2255 the Agents and credentials tab dialogs open on `open` and leave with their content', async ({ page }) => {
  await watchOverlays(page);
  await portal(page, 'admin', 'light');
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
  await overlayLog(page);
  for (const title of ['Create agent', 'Issue credential', 'Change agent association']) {
    const dialog = await openForm(page, title);
    openedWithTransition(await overlayLog(page), ['dialog', title]);
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    closedWithTransition(await overlayLog(page), 'dialog', title);
  }
});


// #2255 evidence, not a regression test: frame-sampled open and close of every overlay the ticket touches, with reduced motion off and on,
// to set against the pinned DS Storybook's `--controlled` stories (`DESIGN/hivemind/plans/PLAN-2255-overlay-motion-evidence/`, measure-storybook.mjs).
// It runs only when HIVEMIND_MOTION_EVIDENCE names the output folder, so no suite pays for it.
const MOTION_OUT = process.env.HIVEMIND_MOTION_EVIDENCE;
// `title` picks one popup when several are in the document (a dialog replacing another).
const sampleFrames = (page, selector, ms, title) => page.evaluate(([target, duration, wanted]) => new Promise(resolve => {
  const frames = []; const start = performance.now();
  const step = () => {
    const t = Math.round(performance.now() - start); const el = wanted ? [...document.querySelectorAll(target)].find(node => node.querySelector('h2')?.textContent === wanted) : document.querySelector(target);
    if (el) {
      const box = el.getBoundingClientRect(); const style = getComputedStyle(el);
      frames.push({ t, present: true, key: `${Math.round(box.x)}|${Math.round(box.y)}|${Math.round(box.width)}|${Number(style.opacity).toFixed(2)}|${style.transform}`,
        starting: el.hasAttribute('data-starting-style'), ending: el.hasAttribute('data-ending-style'), transitionProperty: style.transitionProperty, transitionDuration: style.transitionDuration,
        pointerEvents: style.pointerEvents, inert: !!el.closest('[inert]') });
    } else frames.push({ t, present: false });
    if (t < duration) requestAnimationFrame(step); else resolve(frames);
  };
  requestAnimationFrame(step);
}), [selector, ms, title]);
function summariseFrames(frames, phase) {
  const present = frames.filter(frame => frame.present);
  const distinct = new Set(present.map(frame => frame.key));
  const last = present.at(-1);
  return phase === 'open'
    ? { phase, distinctStates: distinct.size, first: present[0]?.key, final: last?.key, animated: distinct.size >= 3 && present[0]?.key !== last?.key, startedWithStartingStyle: !!present[0]?.starting,
      transition: `${present[0]?.transitionProperty} ${present[0]?.transitionDuration}` }
    : { phase, distinctStates: distinct.size, stayedMountedMs: last?.t ?? 0, animated: present.length >= 3 && distinct.size >= 3, tookEndingStyle: present.some(frame => frame.ending),
      removedAtEnd: !frames.at(-1)?.present, pointerEventsWhileLeaving: [...new Set(present.filter(frame => frame.ending).map(frame => frame.pointerEvents))].join(','), inertWhileLeaving: present.some(frame => frame.ending && frame.inert) };
}
const activeElementOf = page => page.evaluate(() => {
  const node = document.activeElement;
  return !node ? 'none' : `${node.tagName.toLowerCase()}${node.getAttribute('role') ? `[role=${node.getAttribute('role')}]` : ''} "${(node.getAttribute('aria-label') || node.textContent || '').trim().slice(0, 50)}"`;
});
test('#2255 evidence: frame-sampled motion of the group and agent drawers and their dialogs', async ({ page }) => {
  test.skip(!MOTION_OUT, 'evidence run: set HIVEMIND_MOTION_EVIDENCE to an output folder');
  test.setTimeout(playwrightTimeout(420_000));
  await page.setViewportSize({ width: 1440, height: 900 });
  fs.mkdirSync(MOTION_OUT, { recursive: true });
  const results = [];
  const POPUP = { drawer: '[data-slot="drawer-popup"]', dialog: '[data-slot="dialog-popup"]' };
  const keyboard = async (locator, key = 'Enter') => { await locator.focus(); await page.keyboard.press(key); };
  // One overlay, one opening and one closing path: sampled from the trigger until 700 ms after it, focus read once it has settled.
  const measure = async (name, kind, reducedMotion, open, close, title) => {
    const opening = sampleFrames(page, POPUP[kind], 700, title); await open(); const openFrames = await opening;
    await page.waitForTimeout(250);
    const closing = sampleFrames(page, POPUP[kind], 700, title); await close(); const closeFrames = await closing;
    await page.waitForTimeout(450);
    results.push({ name, reducedMotion, focusAfterClose: await activeElementOf(page), open: summariseFrames(openFrames, 'open'), close: summariseFrames(closeFrames, 'close'),
      frames: { open: openFrames.filter((frame, index) => frame.present || index % 8 === 0).slice(0, 60), close: closeFrames.filter((frame, index) => frame.present || index % 8 === 0).slice(0, 60) } });
  };
  // A deletion that commits, done with the keyboard: the confirmation and the drawer under it both leave, sampled together; focus is read after they have gone.
  const measureCommit = async (name, reducedMotion, action) => {
    const dialogFrames = sampleFrames(page, POPUP.dialog, 900); const drawerFrames = sampleFrames(page, POPUP.drawer, 900);
    await action();
    const [dialog, drawer] = [await dialogFrames, await drawerFrames];
    await page.waitForTimeout(450);
    results.push({ name, reducedMotion, focusAfterClose: await activeElementOf(page), confirmation: summariseFrames(dialog, 'close'), drawer: summariseFrames(drawer, 'close'),
      frames: { confirmation: dialog.filter((frame, index) => frame.present || index % 8 === 0).slice(0, 60), drawer: drawer.filter((frame, index) => frame.present || index % 8 === 0).slice(0, 60) } });
  };
  const cancelOf = title => () => page.getByRole('dialog', { name: title, exact: true }).getByRole('button', { name: 'Cancel', exact: true }).click();
  for (const reducedMotion of ['no-preference', 'reduce']) {
    await page.emulateMedia({ reducedMotion });
    // Operator: group drawer and its deletion confirmation, and the details drawer that the ticket names as the model.
    const admin = await portal(page, 'admin', 'light');
    admin.view.agents.push({ agent_id: id(21), display_name: 'Nightly summariser', status: 'active', association_kind: 'none', associated_principal_id: null, association_revision: 1, creator: { kind: 'user', user_id: id(1) }, effective_rights: [] });
    await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
      const body = route.request().postDataJSON();
      if (body.request.tag === 'group_delete') { admin.view.groups = []; admin.view.memberships = []; }
      return route.fulfill({ json: { status: 'completed' } });
    });
    await openIdentity(page);
    await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
    await measure('details drawer, the ticket\'s model (row, Escape)', 'drawer', reducedMotion,
      () => page.getByRole('table', { name: 'Agents', exact: true }).getByRole('row', { name: 'Research assistant, open details', exact: true }).click(), () => page.keyboard.press('Escape'));
    await measure('Agents and credentials tab: Create agent dialog (Cancel)', 'dialog', reducedMotion, () => page.getByRole('button', { name: 'Create agent', exact: true }).click(), cancelOf('Create agent'));
    await measure('Agents and credentials tab: Issue credential dialog (Escape)', 'dialog', reducedMotion, () => page.getByRole('button', { name: 'Issue credential', exact: true }).click(), () => page.keyboard.press('Escape'));
    await page.getByRole('tab', { name: 'Groups', exact: true }).click();
    const groupRow = page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true });
    await measure('group drawer (row, Escape)', 'drawer', reducedMotion, () => groupRow.click(), () => page.keyboard.press('Escape'));
    await measure('group drawer (row, Close button)', 'drawer', reducedMotion, () => groupRow.click(), () => page.getByRole('button', { name: 'Close', exact: true }).click());
    await measure('group drawer (row, header close icon)', 'drawer', reducedMotion, () => groupRow.click(), () => page.getByRole('button', { name: 'Close group drawer', exact: true }).click());
    await groupRow.click();
    await expect(page.getByRole('dialog', { name: 'Research team', exact: true })).toBeVisible();
    await page.waitForTimeout(400);
    await measure('group deletion confirmation (Cancel)', 'dialog', reducedMotion, () => page.getByRole('button', { name: 'Delete group', exact: true }).click(), cancelOf('Remove group'));
    await measure('group deletion confirmation (Escape)', 'dialog', reducedMotion, () => page.getByRole('button', { name: 'Delete group', exact: true }).click(), () => page.keyboard.press('Escape'));
    await page.keyboard.press('Escape');
    await page.waitForTimeout(500);
    await groupRow.click();
    await expect(page.getByRole('dialog', { name: 'Research team', exact: true })).toBeVisible();
    await page.waitForTimeout(400);
    await keyboard(page.getByRole('button', { name: 'Delete group', exact: true }));
    const removal = page.getByRole('dialog', { name: 'Remove group', exact: true });
    await expect(removal).toBeVisible();
    await page.waitForTimeout(400);
    await keyboard(removal.getByRole('checkbox'), 'Space');
    await measureCommit('group deletion committed, keyboard (confirmation, then drawer)', reducedMotion, () => keyboard(removal.getByRole('button', { name: 'Confirm change', exact: true })));
    // Account: the token offered for a new agent, the agent drawer, rename, change privilege.
    const account = await portal(page, 'manage', 'light', { store: true });
    account.view.spaces = [{ space_id: 'demo', actions: resource('manage'), incarnation: spaceIncarnation }];
    account.view.agents[0].effective_rights = [spaceGrant('demo', resource('manage'))];
    account.view.grants = [{ ...spaceGrant('demo', resource('manage')), grant_id: id(30), recipient_kind: 'agent', recipient_id: id(2), status: 'active' }];
    await page.route(/\/access\/agent-space\?/, route => route.fulfill({ json: { status: 'ok', space_id: 'demo', matching_total: 0, owner: '', notes: [], has_more: false, next_offset: null } }));
    await page.goto(`${ORIGIN}/#/account/agents`);
    await openForm(page, 'Create agent');
    await page.getByRole('dialog', { name: 'Create agent', exact: true }).getByRole('textbox', { name: 'Agent name', exact: true }).fill('Nightly import');
    // Completion of the creation dialog opens the token dialog; "Later" closes it.
    await measure('token dialog for a new agent (opened by creating the agent, Later)', 'dialog', reducedMotion,
      () => page.getByRole('dialog', { name: 'Create agent', exact: true }).getByRole('button', { name: 'Create agent', exact: true }).last().click(), () => page.getByRole('dialog', { name: 'Issue API token', exact: true }).getByRole('button', { name: 'Later', exact: true }).click(), 'Issue API token');
    // The one-time credential dialog, issued from the new-agent token dialog (no drawer open: the screen's host), left by its button and by Escape.
    const handoff = 'Save this credential now';
    const issueFromOffer = async name => {
      await openForm(page, 'Create agent');
      await page.getByRole('dialog', { name: 'Create agent', exact: true }).getByRole('textbox', { name: 'Agent name', exact: true }).fill(name);
      await page.getByRole('dialog', { name: 'Create agent', exact: true }).getByRole('button', { name: 'Create agent', exact: true }).last().click();
      await expect(page.getByRole('dialog', { name: 'Issue API token', exact: true })).toBeVisible();
      await page.waitForTimeout(400);
    };
    const submitToken = () => page.getByRole('dialog', { name: 'Issue API token', exact: true }).getByRole('button', { name: 'Issue API token', exact: true }).click();
    await issueFromOffer('Second import');
    await measure('one-time credential dialog, screen host (I have saved it)', 'dialog', reducedMotion, submitToken,
      () => page.getByRole('dialog', { name: handoff, exact: true }).getByRole('button', { name: 'I have saved it', exact: true }).click(), handoff);
    await issueFromOffer('Third import');
    await measure('one-time credential dialog, screen host (Escape)', 'dialog', reducedMotion, submitToken, () => page.keyboard.press('Escape'), handoff);
    await measure('Account agent drawer (Manage, Escape)', 'drawer', reducedMotion, () => page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click(), () => page.keyboard.press('Escape'));
    await measure('Account agent drawer (Manage, Close button)', 'drawer', reducedMotion, () => page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click(), () => page.getByRole('button', { name: 'Close', exact: true }).click());
    await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
    await expect(drawer).toBeVisible();
    await page.waitForTimeout(400);
    await measure('Rename agent dialog (Cancel)', 'dialog', reducedMotion, () => drawer.getByRole('button', { name: 'Rename agent', exact: true }).click(), cancelOf('Rename agent'));
    await measure('Rename agent dialog (Escape)', 'dialog', reducedMotion, () => drawer.getByRole('button', { name: 'Rename agent', exact: true }).click(), () => page.keyboard.press('Escape'));
    await measure('Rename agent dialog (Save, keyboard)', 'dialog', reducedMotion, () => drawer.getByRole('button', { name: 'Rename agent', exact: true }).click(),
      () => keyboard(page.getByRole('dialog', { name: 'Rename agent', exact: true }).getByRole('button', { name: 'Save name', exact: true })));
    // ... and issued from the drawer (the agent drawer's host).
    for (const [path, leave] of [['I have saved it', () => page.getByRole('dialog', { name: handoff, exact: true }).getByRole('button', { name: 'I have saved it', exact: true }).click()], ['Escape', () => page.keyboard.press('Escape')]]) {
      await openForm(page, 'Issue API token');
      await page.waitForTimeout(400);
      await measure(`one-time credential dialog, agent drawer host (${path})`, 'dialog', reducedMotion, submitToken, leave, handoff);
    }
    const changePrivilege = () => page.getByRole('table', { name: 'Agent space access', exact: true }).getByRole('button', { name: 'Actions for demo', exact: true }).click().then(() => page.getByRole('menuitem', { name: 'Change privilege…', exact: true }).click());
    await measure('Change space privilege dialog (Cancel)', 'dialog', reducedMotion, changePrivilege, cancelOf('Change space privilege'));
    await measure('Change space privilege dialog (Save, keyboard)', 'dialog', reducedMotion, async () => {
      await changePrivilege();
      const form = page.getByRole('dialog', { name: 'Change space privilege', exact: true });
      await form.getByRole('combobox', { name: 'Privilege', exact: true }).click();
      await page.getByRole('option', { name: 'Read', exact: true }).click();
    }, () => keyboard(page.getByRole('dialog', { name: 'Change space privilege', exact: true }).getByRole('button', { name: 'Save privilege', exact: true })));
    await measure('Agent deletion confirmation (Cancel)', 'dialog', reducedMotion, () => page.getByRole('button', { name: 'Delete agent', exact: true }).click(), cancelOf('Delete agent'));
    await keyboard(page.getByRole('button', { name: 'Delete agent', exact: true }));
    const agentRemoval = page.getByRole('dialog', { name: 'Delete agent', exact: true });
    await expect(agentRemoval).toBeVisible();
    await page.waitForTimeout(400);
    await keyboard(agentRemoval.getByRole('checkbox'), 'Space');
    await measureCommit('agent deletion committed, keyboard (confirmation, then drawer)', reducedMotion, () => keyboard(agentRemoval.getByRole('button', { name: 'Confirm change', exact: true })));
  }
  fs.writeFileSync(path.join(MOTION_OUT, 'portal-motion.json'), JSON.stringify(results, null, 2));
  const rows = results.map(item => item.confirmation ? `${item.reducedMotion === 'reduce' ? 'reduce' : 'motion'} | ${item.name} | confirmation mounted ${item.confirmation.stayedMountedMs} ms (${item.confirmation.distinctStates} states, ending=${item.confirmation.tookEndingStyle}), drawer mounted ${item.drawer.stayedMountedMs} ms (${item.drawer.distinctStates} states, ending=${item.drawer.tookEndingStyle}) | focus after: ${item.focusAfterClose}`
    : `${item.reducedMotion === 'reduce' ? 'reduce' : 'motion'} | ${item.name} | open: ${item.open.distinctStates} states, starting=${item.open.startedWithStartingStyle}, ${item.open.transition} | close: ${item.close.distinctStates} states, mounted ${item.close.stayedMountedMs} ms, ending=${item.close.tookEndingStyle}, pointer-events ${item.close.pointerEventsWhileLeaving} | focus after: ${item.focusAfterClose}`);
  fs.writeFileSync(path.join(MOTION_OUT, 'portal-motion.txt'), `${rows.join('\n')}\n`);
});

// #2255 evidence: the activation box of every row that opens something, at the three widths of the gate (step 2.2).
test('#2255 evidence: hit regions of the rows that open the group drawer, its details and the agent details', async ({ page }) => {
  test.skip(!MOTION_OUT, 'evidence run: set HIVEMIND_MOTION_EVIDENCE to an output folder');
  test.setTimeout(playwrightTimeout(240_000));
  const found = [];
  for (const viewport of views) {
    await page.setViewportSize(viewport);
    const admin = await portal(page, 'admin', 'light');
    await openIdentity(page);
    await page.getByRole('tab', { name: 'Groups', exact: true }).click();
    const box = async (where, locator) => found.push({ viewport: viewport.width, where, ...(await locator.evaluate(node => { const r = node.getBoundingClientRect(); return { width: Math.round(r.width), height: Math.round(r.height * 10) / 10 }; })) });
    await box('Groups list: row that opens the group drawer', page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true }));
    await page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true }).click();
    await box('Group drawer: member row that opens its details', page.getByRole('table', { name: 'Group members', exact: true }).getByRole('row', { name: 'owner@example.org in Research team, open details', exact: true }));
    await page.keyboard.press('Escape');
    await page.waitForTimeout(500);
    await page.getByRole('tab', { name: 'Agents and credentials', exact: true }).click();
    await box('Agents and credentials: row that opens the agent details', page.getByRole('table', { name: 'Agents', exact: true }).getByRole('row', { name: 'Research assistant, open details', exact: true }));
    admin.view.credentials.push({ credential_id: id(8), principal_id: id(2), description: 'Laptop', expires_at_utc: '2099-01-01T00:00:00Z', revoked_at_utc: null, effective_rights: [] });
  }
  fs.writeFileSync(path.join(MOTION_OUT, 'portal-row-hit-regions.json'), JSON.stringify(found, null, 2));
});

// #2255 evidence, not a regression test: 44 px hit regions of the controls of every overlay the ticket touches, at the three widths of the gate.
// Runs only when HIVEMIND_MOTION_EVIDENCE names the output folder.
test('#2255 evidence: 44 px hit regions in the group and agent overlays', async ({ page }) => {
  test.skip(!MOTION_OUT, 'evidence run: set HIVEMIND_MOTION_EVIDENCE to an output folder');
  test.setTimeout(playwrightTimeout(240_000));
  const found = [];
  const controls = '[role="dialog"] :is(button, [data-slot="input-control"])';
  for (const viewport of views) {
    await page.setViewportSize(viewport);
    const admin = await portal(page, 'admin', 'light');
    admin.view.agents.push({ agent_id: id(21), display_name: 'Nightly summariser', status: 'active', association_kind: 'none', associated_principal_id: null, association_revision: 1, creator: { kind: 'user', user_id: id(1) }, effective_rights: [] });
    await openIdentity(page);
    await page.getByRole('tab', { name: 'Groups', exact: true }).click();
    await page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Research team', exact: true })).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'group drawer', small: await smallTouchTargets(page, controls) });
    await page.getByRole('button', { name: 'Delete group', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Remove group', exact: true })).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'group drawer + deletion confirmation', small: await smallTouchTargets(page, controls) });
    const account = await portal(page, 'manage', 'light', { store: true });
    account.view.spaces = [{ space_id: 'demo', actions: resource('manage'), incarnation: spaceIncarnation }];
    account.view.agents[0].effective_rights = [spaceGrant('demo', resource('manage'))];
    account.view.grants = [{ ...spaceGrant('demo', resource('manage')), grant_id: id(30), recipient_kind: 'agent', recipient_id: id(2), status: 'active' }];
    await page.route(/\/access\/agent-space\?/, route => route.fulfill({ json: { status: 'ok', space_id: 'demo', matching_total: 0, owner: '', notes: [], has_more: false, next_offset: null } }));
    await page.goto(`${ORIGIN}/#/account/agents`);
    // Not touched by this ticket: the same measurement on a dialog that was always mounted, for comparison.
    await openForm(page, 'Create agent');
    found.push({ viewport: viewport.width, overlay: 'Create agent (unchanged dialog)', small: await smallTouchTargets(page, controls),
      inputHeights: await page.locator('[role="dialog"] [data-slot="input-control"]').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height)) });
    await page.getByRole('dialog', { name: 'Create agent', exact: true }).getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Create agent', exact: true })).toHaveCount(0);
    await page.getByRole('button', { name: 'Manage Research assistant', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Research assistant', exact: true });
    await expect(drawer).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'agent drawer', small: await smallTouchTargets(page, controls) });
    await drawer.getByRole('button', { name: 'Rename agent', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Rename agent', exact: true })).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'agent drawer + Rename agent', small: await smallTouchTargets(page, controls),
      inputHeights: await page.locator('[role="dialog"] [data-slot="input-control"]').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height)) });
    await page.getByRole('dialog', { name: 'Rename agent', exact: true }).getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Rename agent', exact: true })).toHaveCount(0);
    await page.getByRole('table', { name: 'Agent space access', exact: true }).getByRole('button', { name: 'Actions for demo', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Change privilege…', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Change space privilege', exact: true })).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'agent drawer + Change space privilege', small: await smallTouchTargets(page, controls) });
    await page.getByRole('dialog', { name: 'Change space privilege', exact: true }).getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Change space privilege', exact: true })).toHaveCount(0);
    await page.getByRole('button', { name: 'Delete agent', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Delete agent', exact: true })).toBeVisible();
    found.push({ viewport: viewport.width, overlay: 'agent drawer + deletion confirmation', small: await smallTouchTargets(page, controls) });
  }
  fs.mkdirSync(MOTION_OUT, { recursive: true });
  fs.writeFileSync(path.join(MOTION_OUT, 'portal-hit-regions.json'), JSON.stringify(found, null, 2));
});

for (const viewport of views) for (const theme of ['light', 'dark']) {
  test(`Account agent space access drawer ${viewport.width} ${theme}`, async ({ page }, info) => {
    await page.setViewportSize(viewport);
    const { drawer, list } = await openAgentSpaces(page, theme);
    const link = list.getByRole('link', { name: 'Read this agent’s notes in demo', exact: true });
    expect((await link.boundingBox()).height).toBeGreaterThanOrEqual(44);
    expect(await drawer.evaluate(node => node.scrollWidth)).toBeLessThanOrEqual((await drawer.boundingBox()).width + 1);
    await drawer.getByRole('heading', { name: 'Space access', exact: true }).scrollIntoViewIfNeeded();
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: info.outputPath('agent-space-drawer.png'), animations: 'disabled' });
  });
}

// #1740, #2228: Users show identity, state and sign-in methods; a user is managed in the drawer of its row (profile,
// sign-in, deployment role, current rights, and the account actions, with no Actions column), and a phone needs no
// horizontal page scroll, with or without the drawer.
for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) test(`Users composition ${viewport.width}`, async ({ page }) => {
  await page.setViewportSize(viewport);
  const state = await portal(page, 'admin', 'light');
  state.view.users.push({ user_id: id(11), display_email: 'ada@example.org', status: 'active', source: 'local', directory_managed: false,
    sign_in: { local: 'active', external: 0 }, effective_rights: [{ resource_kind: 'space', resource_id: 'team-research', actions: ['read'] }] });
  await openIdentity(page);
  const users = page.getByRole('table', { name: 'Users', exact: true });
  await expect(users.getByRole('columnheader')).toHaveText(['User', 'State', 'Sign-in methods', 'Deployment role']);
  await expect(users.getByRole('button')).toHaveCount(0);
  // Cut by the programme: no account source, directory or email-authority column.
  await expect(page.locator('#identityPage')).not.toContainText(/Account source|Directory|Email authority|SCIM/);
  await expect(users.getByText(id(11))).toHaveCount(0);
  const details = await openUser(page, 'ada@example.org');
  await expect(details).toContainText(id(11));
  await expect(details.getByRole('heading', { name: 'Groups and current rights', exact: true })).toBeVisible();
  const rights = details.getByRole('table', { name: 'Current rights', exact: true });
  await expect(rights.getByRole('row', { name: /team-research/ })).toContainText('space: team-research');
  await expect(rights.getByRole('row', { name: /team-research/ }).locator('[data-slot="badge"]')).toHaveText(['Read']);
  await expect(details.getByRole('heading', { level: 3 })).toHaveText(['Sign-in', 'Deployment role', 'Groups and current rights']);
  await expect(details.getByRole('button').and(details.locator('[data-variant="danger"]'))).toHaveText(['Delete user…']);
  expect(await drawerActions(details)).toEqual(['Reset local access…', 'Disable local sign-in…', 'End all sessions…', 'Delete user…', 'Suspend user…']);
  expect(await details.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await details.getByRole('button', { name: 'Suspend user…', exact: true }).click();
  const confirmation = page.getByRole('dialog', { name: 'Suspend user', exact: true });
  await expect(confirmation.getByRole('button', { name: 'Confirm change', exact: true })).toBeDisabled();
  await confirmation.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(confirmation).toHaveCount(0);
  await expect(details).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(details).toHaveCount(0);
  // The operator's own drawer offers neither suspension nor local reset (no self-lockout).
  const own = await openUser(page, 'owner@example.org');
  expect(await drawerActions(own)).toEqual(['Add local sign-in', 'End all sessions…']);
  await page.keyboard.press('Escape');
  await expect(own).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(state.calls).toEqual([]);
});

// #1740 R1-F2: the store contract has no credential ceiling or capability flag; a ledger session keeps both and
// sends the ceiling it selected, so an issued ledger credential is not left without access.
for (const store of [false, true]) test(`credential ceilings: ${store ? 'cut on a store session' : 'kept and sent on a ledger session'}`, async ({ page }) => {
  await portal(page, 'admin', 'light', { store });
  await openIdentity(page);
  const form = await chooseAgent(page);
  await expect(form.getByRole('combobox', { name: 'Resource ceiling', exact: true })).toHaveCount(store ? 0 : 1);
  await expect(form.getByRole('checkbox', { name: 'Allow ingestion', exact: true })).toHaveCount(store ? 0 : 1);
  await expect(form.getByRole('textbox', { name: 'Expiry (UTC, optional)', exact: true })).toBeVisible();
  await expect(form.getByRole('combobox', { name: 'Duration', exact: true })).toHaveCount(0);
  const description = form.getByRole('textbox', { name: 'Description', exact: true });
  if (store) {
    await description.fill('Operator import');
  } else {
    await expect(description).toHaveCount(0);
    await form.getByRole('combobox', { name: 'Resource ceiling', exact: true }).click();
    await page.getByRole('option', { name: 'team-research', exact: true }).click();
    await form.getByRole('checkbox', { name: 'Allow ingestion', exact: true }).check();
  }
  const issued = page.waitForRequest(`${ORIGIN}/api/auth17/browser/access/actions`);
  await form.getByRole('button', { name: 'Issue credential', exact: true }).click();
  expect((await issued).postDataJSON().request).toEqual({ agent_id: id(2),
    ...(store ? { description: 'Operator import' } : {}),
    expires_at_utc: null,
    resource_ceiling: store ? [] : [{ resource_kind: 'space', resource_id: 'team-research', actions: ['read'] }],
    capability_flags: store ? [] : ['ingest'] });
});

// #2228: the 44px pointer region of every control of a drawer taller than its panel. The sticky header and footer legitimately
// cover a control scrolled under them, which says nothing about its hit region, so each control is first scrolled to the
// middle of the panel and measured there.
async function drawerTouchTargets(page, drawer) {
  const buttons = drawer.getByRole('button');
  const found = [];
  for (let index = 0, count = await buttons.count(); index < count; index += 1) {
    const button = buttons.nth(index);
    await button.evaluate(node => { node.scrollIntoView({ block: 'center' }); node.setAttribute('data-touch-probe', ''); });
    found.push(...await smallTouchTargets(page, '[data-touch-probe]'));
    await button.evaluate(node => node.removeAttribute('data-touch-probe'));
  }
  return found;
}
// #2228: the DS parts a user drawer uses (it has plain small buttons, badges and a compact rights table, unlike the group
// drawer), measured for the comparison against the pinned Storybook (`PLAN-2228-user-drawer-evidence/compare-storybook.mjs`).
const USER_DRAWER_PARTS = {
  ...DRAWER_PARTS,
  'button.secondary.sm': '[data-slot="drawer-panel"] button[data-variant="secondary"][data-size="sm"]',
  'lozenge.success': '[data-slot="drawer-panel"] [data-slot="lozenge"][data-status="success"]',
  'lozenge.neutral': '[data-slot="drawer-panel"] [data-slot="lozenge"][data-status="neutral"]',
  'badge': '[data-slot="drawer-panel"] [data-slot="badge"]',
  // The person's Avatar beside the name, the level Badge of a right at Manage, and the icon button that copies the user ID (#2228).
  'avatar.sm': '[data-slot="drawer-panel"] [data-slot="avatar"]',
  'badge.blue': '[data-slot="drawer-panel"] table [data-slot="badge"][data-color="blue"]',
  'button.ghost.icon-sm': '[data-slot="drawer-panel"] button[data-action="copy-value"]',
  // The open user's row stays marked behind the drawer, as in the validated mock.
  'table.row.selected': '[data-slot="table-row"][data-selected]',
};
// #2228: the DS Drawer and Dialog fade or slide only when they stay mounted and their `open` prop changes (they jump when mounted
// already open, and vanish when unmounted on close). This records, from the page, what each popup does: whether it appears with the DS
// starting style, and whether it is still attached, with its content, while it carries the ending style.
async function watchDrawerMotion(page) {
  await page.evaluate(() => {
    const slots = { 'drawer-popup': 'drawer', 'dialog-popup': 'dialog' };
    const popupsOf = node => node.nodeType === 1
      ? [...(node.matches('[data-slot$="-popup"]') ? [node] : []), ...node.querySelectorAll('[data-slot="drawer-popup"], [data-slot="dialog-popup"]')] : [];
    window.__drawerMotion = { mounts: [], endings: [] };
    const seen = new WeakSet();
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          for (const popup of popupsOf(node)) {
            if (!slots[popup.dataset.slot] || seen.has(popup)) continue;
            seen.add(popup);
            window.__drawerMotion.mounts.push({ slot: slots[popup.dataset.slot], starting: popup.hasAttribute('data-starting-style') });
          }
        }
        const target = record.target;
        if (record.type === 'attributes' && record.attributeName === 'data-ending-style' && target.hasAttribute('data-ending-style') && slots[target.dataset?.slot]) {
          window.__drawerMotion.endings.push({ slot: slots[target.dataset.slot], attached: target.isConnected,
            title: target.querySelector('[data-slot$="-header"] h2')?.textContent ?? '',
            content: !!target.querySelector('[aria-label="Profile"], form') });
        }
      }
    }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-ending-style'] });
  });
}
const drawerMotion = page => page.evaluate(() => window.__drawerMotion);
const motionOf = async (page, slot) => { const motion = await drawerMotion(page); return { mounts: motion.mounts.filter(item => item.slot === slot), endings: motion.endings.filter(item => item.slot === slot) }; };

// #2228: a user is managed in a drawer opened from its row: profile, sign-in, deployment role, groups and current rights,
// then Delete user… (the only danger button), Suspend user… and Close. The same requests as the former row menu; a refusal
// shows without closing the drawer; the six runs are the width and theme axes of the comparison record.
for (const viewport of views) for (const theme of ['light', 'dark']) test(`#2228 a user drawer: structure, one danger button, refusal and uncertainty leave it open ${viewport.width} ${theme}`, async ({ page }) => {
  await page.setViewportSize(viewport);
  const state = await portal(page, 'admin', theme);
  // The data of the validated mock's second user, so the comparison with the mock is between like and like.
  const ada = { user_id: id(11), display_email: 'camille.durand@lesur.ai', display_name: 'Camille Durand', display_name_revision: 'r1', email_revision: 'r1', status: 'active',
    source: 'local', directory_managed: false, deployment_grant_id: null, sign_in: { local: 'active', external: 1 },
    effective_rights: [{ resource_kind: 'project', resource_id: 'Portal', actions: ['read', 'write'] },
      { resource_kind: 'space', resource_id: 'design-notes', actions: ['read', 'write', 'manage'] }, { resource_kind: 'space', resource_id: 'billing-api', actions: ['read'] }] };
  state.view.users.push(ada);
  for (const [index, name] of ['Design', 'Portal squad'].entries()) {
    state.view.groups.push({ group_id: id(13 + index), display_name: name, status: 'active', source: 'local', can_manage_members: true, effective_rights: [] });
    state.view.memberships.push({ membership_id: id(15 + index), group_id: id(13 + index), member_kind: 'user', member_id: ada.user_id, status: 'active', source: 'local', effective_rights: [] });
  }
  const requests = [];
  const outcomes = [];
  // A request held until released, to see the drawer while a change is in flight.
  let hold = null;
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, async route => {
    const body = route.request().postDataJSON(); requests.push(body);
    const wait = hold; hold = null;
    if (wait) await wait;
    const next = outcomes.shift();
    if (next) return route.fulfill(next);
    if (body.request.terminal_status === 'deleted') ada.status = 'deleted';
    return route.fulfill({ json: { status: 'completed' } });
  });
  await openIdentity(page);
  await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('table', { name: 'Users', exact: true }).getByRole('columnheader', { name: 'Actions' })).toHaveCount(0);
  if (viewport.width === 1440 || viewport.width === 390) await page.screenshot({ path: path.join(IDENTITY_2228, `users-list-${viewport.width}-${theme}.png`), animations: 'disabled' });
  // The row is a keyboard control: Enter opens its drawer, whose title is the email.
  const row = page.getByRole('table', { name: 'Users', exact: true }).getByRole('row', { name: 'camille.durand@lesur.ai, open user', exact: true });
  await row.focus();
  await watchDrawerMotion(page);
  await page.keyboard.press('Enter');
  const drawer = page.getByRole('dialog', { name: 'camille.durand@lesur.ai', exact: true });
  await expect(drawer).toBeVisible();
  // It slides in: the popup is added with the DS starting style (a drawer mounted already open would have none).
  expect((await motionOf(page, 'drawer')).mounts).toEqual([{ slot: 'drawer', starting: true }]);
  await expect(page.locator('[data-slot="drawer-popup"]')).not.toHaveAttribute('data-starting-style', '');
  const region = name => drawer.getByRole('region', { name, exact: true });
  await expect(drawer.getByRole('heading', { level: 3 })).toHaveText(['Sign-in', 'Deployment role', 'Groups and current rights']);
  await expect(region('Profile')).toContainText('Camille Durand');
  await expect(region('Profile')).toContainText('Active');
  await expect(region('Profile')).toContainText(id(11));
  // The person is drawn as elsewhere in the Portal (decorative DS Avatar beside the name), and the ID is copied with the icon button
  // of the group and agent drawers.
  await expect(region('Profile').locator('[data-slot="avatar"]')).toHaveCount(1);
  await expect(region('Profile').getByRole('button')).toHaveCount(4);
  await expect(drawer.getByRole('region', { name: 'Profile', exact: true }).getByRole('button', { name: 'Merge…', exact: true })).toBeVisible(); // #2747
  await expect(region('Profile').getByRole('button', { name: 'Edit name', exact: true })).toBeVisible();
  await expect(region('Profile').getByRole('button', { name: 'Edit email', exact: true })).toBeVisible();
  await expect(region('Profile').getByRole('button', { name: 'Copy user ID', exact: true })).toHaveAttribute('data-action', 'copy-value');
  // And in the Users list, one decorative Avatar per person (the same SpacePerson as the Spaces list's owner column).
  await expect(page.locator('table[aria-label="Users"] [data-slot="avatar"]')).toHaveCount(2);
  await expect(region('Sign-in')).toContainText('Local password + TOTP');
  await expect(region('Sign-in').getByRole('button')).toHaveText(['Reset local access…', 'Disable local sign-in…', 'End all sessions…']);
  await expect(region('Deployment role')).toContainText('Not an operator');
  await expect(region('Deployment role').getByRole('button')).toHaveText(['Grant operator access…']);
  // Groups and current rights are read-only, from the data the server already gives.
  await expect(region('Groups and current rights').locator('.hm-identity-inline [data-slot="badge"]')).toHaveText(['Design', 'Portal squad']);
  const rights = region('Groups and current rights').getByRole('table', { name: 'Current rights', exact: true });
  // Each right is its resource and its level as a Badge with its label, as the Account agents drawer shows a privilege.
  await expect(rights.getByRole('row', { name: /design-notes/ }).locator('[data-slot="badge"]')).toHaveText(['Manage']);
  await expect(rights.getByRole('row', { name: /billing-api/ }).locator('[data-slot="badge"]')).toHaveText(['Read']);
  await expect(rights.getByRole('row', { name: /Portal/ })).toContainText('project: Portal');
  await expect(rights.getByRole('row', { name: /Portal/ }).locator('[data-slot="badge"]')).toHaveText(['Read + write']);
  await expect(region('Groups and current rights').getByRole('button')).toHaveCount(0);
  // Delete user… is the drawer's only danger-styled button.
  await expect(drawer.locator('button[data-variant="danger"]')).toHaveText(['Delete user…']);
  await expect(drawer.locator('[data-slot="drawer-footer"]').getByRole('button')).toHaveText(['Delete user…', 'Suspend user…', 'Close']);
  expect(await drawer.locator('[data-slot="drawer-panel"]').evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  // The pointer left where the navigation was clicked can hover a control of the drawer: measure the resting state.
  await page.mouse.move(1, 1);
  // The DS row fill transitions: measure it once opaque.
  await expect(page.locator('[data-slot="table-row"][data-selected]')).toHaveCSS('background-color', /^rgb\(/);
  await measureParts(page, USER_DRAWER_PARTS, `product-drawer-${viewport.width}-${theme}.json`, IDENTITY_2228);
  fs.writeFileSync(path.join(IDENTITY_2228, `candidate-fingerprint-${viewport.width}-${theme}.json`), JSON.stringify(await drawerFingerprint(drawer), null, 2));
  await page.screenshot({ path: path.join(IDENTITY_2228, `user-drawer-top-${viewport.width}-${theme}.png`), animations: 'disabled' });
  expect(await drawerTouchTargets(page, drawer)).toEqual([]);
  await region('Groups and current rights').scrollIntoViewIfNeeded();
  await drawer.getByText('Rights are changed from a group, a project or a space, not from this drawer.').scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(IDENTITY_2228, `user-drawer-bottom-${viewport.width}-${theme}.png`), animations: 'disabled' });
  // Keyboard: from the first action, Tab moves through the drawer and never leaves it; the focus ring is the DS one.
  await drawer.getByRole('button', { name: 'Edit name', exact: true }).focus();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  expect(await drawer.evaluate(node => node.contains(document.activeElement))).toBe(true);
  await expect(drawer.locator(':focus-visible')).toHaveCount(1);
  if (viewport.width === 1440) await page.screenshot({ path: path.join(IDENTITY_2228, `user-drawer-focus-${viewport.width}-${theme}.png`), animations: 'disabled' });
  // Its edit dialogs stay mounted too, so they fade like the DS Dialog: added with the starting style, still attached with their content under
  // the ending style when closed, then removed; and each opening is clean (what was typed before Cancel is not kept).
  await drawer.getByRole('button', { name: 'Edit name', exact: true }).click();
  const edit = page.getByRole('dialog', { name: 'Edit name', exact: true });
  await expect(edit).toBeVisible();
  await edit.getByRole('textbox', { name: 'Name' }).fill('Typed then cancelled');
  await edit.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
  await drawer.getByRole('button', { name: 'Edit name', exact: true }).click();
  await expect(edit.getByRole('textbox', { name: 'Name' })).toHaveValue('Camille Durand');
  await edit.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
  const dialogMotion = await motionOf(page, 'dialog');
  expect(dialogMotion.mounts).toEqual([{ slot: 'dialog', starting: true }, { slot: 'dialog', starting: true }]);
  expect(dialogMotion.endings).toEqual([{ slot: 'dialog', attached: true, title: 'Edit name', content: true }, { slot: 'dialog', attached: true, title: 'Edit name', content: true }]);
  await expect(drawer.getByRole('button', { name: 'Edit name', exact: true })).toBeFocused();
  // Escape closes the drawer and returns focus to the row. It slides out: the popup stays attached, with its content, under the
  // DS ending style, and is removed once the transition has finished (a drawer unmounted on close would never carry it).
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(row).toBeFocused();
  expect((await motionOf(page, 'drawer')).endings).toEqual([{ slot: 'drawer', attached: true, title: 'camille.durand@lesur.ai', content: true }]);

  // A refusal stays on the confirmation and on the drawer; the person can cancel and the drawer is still open.
  await row.click();
  await expect(drawer).toBeVisible();
  outcomes.push({ status: 403, json: { error: 'control_authority' } });
  await drawer.getByRole('button', { name: 'Delete user…', exact: true }).click();
  const deletion = page.getByRole('dialog', { name: 'Delete user', exact: true });
  await expect(deletion).toContainText('across all tenants');
  await deletion.getByRole('checkbox').check();
  // While the request is in flight every action of the drawer is disabled and the dialog says it is sending.
  let release; hold = new Promise(resolve => { release = resolve; });
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(deletion.getByRole('button', { name: /Sending|Confirm change/ }).last()).toBeDisabled();
  for (const label of ['Edit name', 'Edit email', 'Reset local access…', 'End all sessions…', 'Grant operator access…', 'Delete user…', 'Suspend user…']) {
    // By slot, not role: the drawer is hidden from the accessibility tree while the dialog is open over it.
    await expect(page.locator('[data-slot="drawer-popup"] button', { hasText: label })).toBeDisabled();
  }
  if (viewport.width === 1440) await page.screenshot({ path: path.join(IDENTITY_2228, `user-drawer-busy-${viewport.width}-${theme}.png`), animations: 'disabled' });
  release();
  await expect(deletion.getByRole('alert')).toContainText('does not authorize');
  await measureParts(page, DIALOG_PARTS, `product-dialog-${viewport.width}-${theme}.json`, IDENTITY_2228);
  if (viewport.width === 1440 && theme === 'light') await page.screenshot({ path: path.join(IDENTITY_2228, 'user-drawer-refused-1440-light.png'), animations: 'disabled' });
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({ route: 'reductions', request: { tag: 'principal_reduce', principal_kind: 'user', principal_id: ada.user_id, terminal_status: 'deleted' } });
  await deletion.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(deletion).toHaveCount(0);
  await expect(drawer).toBeVisible();
  // Focus goes back to the control that opened the dialog, inside the drawer.
  await expect(drawer.getByRole('button', { name: 'Delete user…', exact: true })).toBeFocused();
  await expect(drawer.getByRole('alert')).toContainText('does not authorize');
  // The refusal is the design system's danger Banner, as in the dialogs, not a line of text.
  await expect(drawer.locator('[data-slot="banner"][data-status="danger"]')).toHaveCount(1);
  if (viewport.width === 1440 && theme === 'light') {
    // An unconfirmed result keeps today's behaviour: the drawer says so, another action is not sent, only the same request is retried.
    outcomes.push({ json: { status: 'pending' } });
    await drawer.getByRole('button', { name: 'Suspend user…', exact: true }).click();
    const suspension = page.getByRole('dialog', { name: 'Suspend user', exact: true });
    await suspension.getByRole('checkbox').check();
    await suspension.getByRole('button', { name: 'Confirm change', exact: true }).click();
    await expect(suspension).toHaveCount(0);
    expect(requests).toHaveLength(2);
    expect(requests[1]).toMatchObject({ route: 'reductions', request: { tag: 'principal_reduce', principal_kind: 'user', principal_id: ada.user_id, terminal_status: 'suspended' } });
    await expect(drawer).toBeVisible();
    await expect(drawer.getByText(/Unconfirmed request/)).toBeVisible();
    await page.screenshot({ path: path.join(IDENTITY_2228, 'user-drawer-unconfirmed-1440-light.png'), animations: 'disabled' });
    await drawer.getByRole('button', { name: 'End all sessions…', exact: true }).click();
    const blocked = page.getByRole('dialog', { name: 'End all sessions', exact: true });
    await blocked.getByRole('checkbox').check();
    await blocked.getByRole('button', { name: 'Confirm change', exact: true }).click();
    await expect(blocked.getByRole('alert')).toContainText('A previous result is unconfirmed');
    expect(requests).toHaveLength(2);
    await blocked.getByRole('button', { name: 'Cancel', exact: true }).click();
    await drawer.getByRole('button', { name: 'Retry the same unconfirmed request', exact: true }).click();
    await expect.poll(() => requests.length).toBe(3);
    expect(requests[2]).toEqual(requests[1]);
    await expect(drawer).toBeVisible();
    return;
  }
  // The corrected attempt sends the same request; the deleted user keeps its drawer, now without any action.
  await drawer.getByRole('button', { name: 'Delete user…', exact: true }).click();
  await deletion.getByRole('checkbox').check();
  await deletion.getByRole('button', { name: 'Confirm change', exact: true }).click();
  await expect(deletion).toHaveCount(0);
  expect(requests).toHaveLength(2);
  expect(requests[1].request).toEqual(requests[0].request);
  await expect(region('Profile')).toContainText('Deleted');
  expect(await drawerActions(drawer)).toEqual(['Merge…']); // #2747: a deleted account keeps only the merge of its address
  // The control that had focus (Delete user…) is gone: once the confirmation has faded, focus is on purpose inside the modal drawer
  // (its Close button), not on the page row behind it or on nothing.
  await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'Close', exact: true })).toBeFocused();
  expect(await page.evaluate(() => document.querySelector('[data-slot="drawer-popup"]')?.contains(document.activeElement))).toBe(true);
  await page.screenshot({ path: path.join(IDENTITY_2228, `user-drawer-deleted-${viewport.width}-${theme}.png`), animations: 'disabled' });
});

// #2228: the drawer's motion is the DS Drawer's (about 300 ms through its starting and ending styles), and `prefers-reduced-motion`
// removes it, as the component already does. The drawer is also removed, not merely hidden, once it has slid out.
for (const reducedMotion of ['no-preference', 'reduce']) test(`#2228 the user drawer moves with the DS motion, none under reduced motion (${reducedMotion})`, async ({ page }) => {
  await page.emulateMedia({ reducedMotion });
  await page.setViewportSize(views[0]);
  const state = await portal(page, 'admin', 'light');
  state.view.users.push({ user_id: id(11), display_email: 'ada@example.org', status: 'active', source: 'local', directory_managed: false, deployment_grant_id: null,
    sign_in: { local: 'active', external: 0 }, effective_rights: [] });
  await openIdentity(page);
  await watchDrawerMotion(page);
  const popup = page.locator('[data-slot="drawer-popup"]');
  await expect(popup).toHaveCount(0);
  await openUser(page, 'ada@example.org');
  // A user with no right shows the design system's empty state, not a line of text.
  await expect(popup.locator('[data-slot="empty-state"]')).toContainText('No effective access');
  const transition = () => popup.evaluate(node => { const style = getComputedStyle(node); return { property: style.transitionProperty, seconds: style.transitionDuration.split(',').map(value => parseFloat(value)) }; });
  const { property, seconds } = await transition();
  expect(Math.max(...seconds)).toBeGreaterThan(0);
  // With motion the drawer slides; under reduced motion the design system replaces the slide by a fade of opacity alone (the legacy
  // stylesheet no longer switches it off: #2265).
  if (reducedMotion === 'reduce') expect(property).toBe('opacity');
  else expect(property).toContain('transform');
  await page.keyboard.press('Escape');
  await expect(popup).toHaveCount(0);
  expect((await motionOf(page, 'drawer')).mounts).toHaveLength(1);
  // Reopened from the same mounted drawer: it slides in again, with the user it shows now.
  await openUser(page, 'ada@example.org');
  const reopened = (await motionOf(page, 'drawer')).mounts;
  expect(reopened).toHaveLength(2);
  expect(reopened[1]).toEqual({ slot: 'drawer', starting: true });
});

// #2228: frame-sampled opening and every closing path of the drawer and of each dialog it opens (Dashboard reference gate 3.1): Escape, the
// header close control, the footer cancel, the completion of the overlay's action, and the removal of the parent overlay (browser Back
// while a dialog is open), with reduced motion off and on at 1440x900. Written, with the raw frames, for the comparison with the design
// system's `--controlled` stories (`PLAN-2228-user-drawer-evidence/compare-motion.mjs`). Asserted: with motion, every opening and closing is
// animated (at least three states) and the overlay stays in the document, with its content, while it exits; without, nothing moves.
for (const reducedMotion of ['no-preference', 'reduce']) test(`#2228 frame-sampled motion of the user drawer and its dialogs, every closing path (${reducedMotion})`, async ({ page }) => {
  test.setTimeout(playwrightTimeout(120_000));
  await page.emulateMedia({ reducedMotion });
  await page.setViewportSize(views[0]);
  const state = await portal(page, 'admin', 'light');
  const camille = { user_id: id(11), display_email: 'camille.durand@lesur.ai', display_name: 'Camille Durand', display_name_revision: 'r1', email_revision: 'r1', status: 'active',
    source: 'local', directory_managed: false, deployment_grant_id: null, sign_in: { local: 'active', external: 1 }, effective_rights: [] };
  state.view.users.push(camille);
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON();
    if (body.request.terminal_status === 'deleted') camille.status = 'deleted';
    return route.fulfill({ json: { status: 'completed' } });
  });
  await openIdentity(page);
  // Two tabs in the history, so that Back later leaves the Users tab for the Groups tab while the screen stays mounted.
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  await page.getByRole('tab', { name: 'Users', exact: true }).click();
  const drawerSelector = '[data-slot="drawer-popup"]', dialogSelector = '[data-slot="dialog-popup"]';
  const drawer = page.getByRole('dialog', { name: 'camille.durand@lesur.ai', exact: true });
  const results = [], raw = {};
  const record = (overlay, path, opening, closing) => {
    results.push({ overlay, path, open: opening && summarizeOpen(opening), close: closing && summarizeClose(closing) });
    raw[`${overlay}:${path}`] = { open: opening, close: closing };
  };
  const openDrawer = () => sampleMotion(page, drawerSelector, () => userRow(page, 'camille.durand@lesur.ai').getByRole('cell').first().click());
  const dialogOf = title => page.getByRole('dialog', { name: title, exact: true });
  // The drawer: opening, then each way the page offers to close it.
  const drawerPaths = { escape: () => page.keyboard.press('Escape'), 'header-close': () => drawer.getByRole('button', { name: 'Close user drawer', exact: true }).click(),
    'footer-close': () => drawer.getByRole('button', { name: 'Close', exact: true }).click() };
  for (const [path, close] of Object.entries(drawerPaths)) {
    const opening = await openDrawer();
    await expect(page.locator(drawerSelector)).not.toHaveAttribute('data-starting-style', '');
    record('drawer', path, opening, await sampleMotion(page, drawerSelector, close));
    await expect(page.locator(drawerSelector)).toHaveCount(0);
  }
  await openDrawer();
  await expect(drawer).toBeVisible();
  // Each dialog: its opening, then Escape, the header close control, Cancel, completing its action, and (for two) the parent leaving.
  const dialogs = [
    { name: 'edit-name', opener: 'Edit name', title: 'Edit name', complete: async dialog => { await dialog.getByRole('textbox', { name: 'Name' }).fill('Camille D.'); await dialog.getByRole('button', { name: 'Save', exact: true }).click(); }, parent: true },
    { name: 'edit-email', opener: 'Edit email', title: 'Edit user email', complete: async dialog => { await dialog.getByRole('button', { name: 'Save email', exact: true }).click(); }, parent: false },
    { name: 'grant-operator', opener: 'Grant operator access…', title: 'Grant operator access', complete: async dialog => { await dialog.getByRole('textbox', { name: 'Purpose' }).fill('Manage'); await dialog.getByRole('button', { name: 'Grant operator access', exact: true }).click(); }, parent: false },
    { name: 'merge', opener: 'Merge…', title: 'Merge account', complete: async dialog => { await dialog.getByRole('combobox', { name: 'Account to keep' }).click(); await page.getByRole('option').first().click(); await dialog.getByRole('checkbox').check(); await dialog.getByRole('button', { name: 'Merge account', exact: true }).click(); }, parent: false },
    { name: 'delete-confirmation', opener: 'Delete user…', title: 'Delete user', complete: async dialog => { await dialog.getByRole('checkbox').check(); await dialog.getByRole('button', { name: 'Confirm change', exact: true }).click(); }, parent: true },
  ];
  for (const { name, opener, title, complete, parent } of dialogs) {
    const dialog = dialogOf(title);
    const closers = { escape: () => page.keyboard.press('Escape'), 'header-close': () => page.locator('[data-slot="dialog-header"] button').click(),
      cancel: () => dialog.getByRole('button', { name: 'Cancel', exact: true }).click() };
    for (const [path, close] of Object.entries(closers)) {
      const opening = await sampleMotion(page, dialogSelector, () => drawer.getByRole('button', { name: opener, exact: true }).click());
      await expect(page.locator(dialogSelector)).not.toHaveAttribute('data-starting-style', '');
      record(name, path, opening, await sampleMotion(page, dialogSelector, close));
      await expect(page.locator(dialogSelector)).toHaveCount(0);
    }
    if (parent) {
      // The parent overlay is removed while the dialog is open: browser Back leaves the Users tab. The shell then replaces the whole screen
      // region (its heading and tabs are disconnected in the same frame as the drawer and the dialog), so no overlay of it can animate:
      // measured and recorded, not asserted as an animation. Existing shell behaviour, the same for every drawer of Identity & Access.
      await sampleMotion(page, dialogSelector, () => drawer.getByRole('button', { name: opener, exact: true }).click(), 400);
      const heading = await page.locator('h1').first().elementHandle();
      const closing = await sampleMotion(page, dialogSelector, () => page.goBack());
      expect(await heading.evaluate(node => node.isConnected), 'the screen heading is replaced too').toBe(false);
      record(name, 'parent-removed (whole screen replaced)', null, closing);
      await expect(page.locator(dialogSelector)).toHaveCount(0);
      await expect(page.getByRole('tab', { name: 'Groups', exact: true })).toHaveAttribute('aria-selected', 'true');
      await page.goForward();
      await expect(page.getByRole('tab', { name: 'Users', exact: true })).toHaveAttribute('aria-selected', 'true');
      await openDrawer();
      await expect(drawer).toBeVisible();
    }
    // Completing the action closes the dialog; the delete leaves the drawer open on a deleted user.
    const opening = await sampleMotion(page, dialogSelector, () => drawer.getByRole('button', { name: opener, exact: true }).click());
    await expect(page.locator(dialogSelector)).not.toHaveAttribute('data-starting-style', '');
    record(name, 'action-complete', opening, await sampleMotion(page, dialogSelector, () => complete(dialogOf(title))));
    await expect(page.locator(dialogSelector)).toHaveCount(0);
    await expect(drawer).toBeVisible();
  }
  const summary = results.map(({ overlay, path, open, close }) => ({ overlay, path, open, close }));
  fs.writeFileSync(path.join(IDENTITY_2228, `motion-candidate-${reducedMotion}.json`), JSON.stringify(summary, null, 2));
  fs.writeFileSync(path.join(IDENTITY_2228, `motion-raw-candidate-${reducedMotion}.json`), JSON.stringify(raw));
  for (const { overlay, path: how, open, close } of summary) {
    const label = `${overlay} / ${how}`;
    if (how.includes('whole screen replaced')) { expect(close.removed, `${label} is removed`).toBe(true); continue; }
    if (open) expect(open.appeared, `${label} opens`).toBe(true);
    expect(close.removed, `${label} is removed after closing`).toBe(true);
    if (reducedMotion === 'reduce') continue;
    if (open) { expect(open.startedWithStartingStyle, `${label} opens from the starting style`).toBe(true); expect(open.animated, `${label} opening is animated`).toBe(true); }
    expect(close.endingStyleSeen, `${label} closes under the ending style`).toBe(true);
    expect(close.contentRendered, `${label} keeps its content while it exits`).toBe(true);
    expect(close.animated, `${label} closing is animated`).toBe(true);
  }
});

// #2228, Dashboard reference gate 3.2: for every action of the drawer that removes, hides or replaces the focused control or its trigger, the
// action is performed with the keyboard and `document.activeElement` is recorded once the screen has settled. Focus must be on a deliberate,
// visible target inside the modal drawer: never on `body`, on a removed element, or on the page behind it.
test('#2228 focus lands inside the drawer after every action that removes or replaces the focused control', async ({ page }) => {
  test.setTimeout(playwrightTimeout(120_000));
  await page.setViewportSize(views[0]);
  const state = await portal(page, 'admin', 'light');
  const make = (n, email, extra = {}) => ({ user_id: id(n), display_email: email, display_name: email.split('@')[0], display_name_revision: 'r1', email_revision: 'r1', status: 'active', source: 'local',
    directory_managed: false, deployment_grant_id: null, sign_in: { local: 'active', external: 1 }, effective_rights: [], ...extra });
  const users = Object.fromEntries([['delete', 20], ['suspend', 21], ['grant', 22], ['revoke', 23], ['add', 24], ['reset', 25], ['disable', 26], ['sessions', 27], ['edit', 28]]
    .map(([name, n]) => [name, make(n, `${name}@example.org`, name === 'revoke' ? { deployment_grant_id: id(60) } : name === 'add' ? { sign_in: { local: null, external: 1 } } : {})]));
  state.view.users.push(...Object.values(users));
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const body = route.request().postDataJSON(), request = body.request;
    const user = state.view.users.find(row => row.user_id === (request.principal_id ?? request.target_id ?? request.user_id));
    if (request.terminal_status && user) user.status = request.terminal_status;
    if (request.tag === 'grant_remove') state.view.users.forEach(row => { if (row.deployment_grant_id === request.grant_id) row.deployment_grant_id = null; });
    if (body.route === 'deployment-grants' && user) user.deployment_grant_id = id(61);
    if (request.tag === 'user_display_name_set' && user) user.display_name = request.display_name;
    if (request.tag === 'user_email_set' && user) user.display_email = request.email;
    return route.fulfill({ json: { status: 'completed' } });
  });
  await page.route(`${ORIGIN}/api/auth17/browser/local/accounts`, route => {
    const body = route.request().postDataJSON();
    const user = state.view.users.find(row => row.user_id === body.account.user_id);
    if (body.mode === 'bind' || body.mode === 'reset') { user.sign_in = { ...user.sign_in, local: 'setup' }; return route.fulfill({ json: { user_id: user.user_id, access: 'setup.accessvalue' } }); }
    if (body.mode === 'disable') user.sign_in = { ...user.sign_in, local: 'disabled' };
    return route.fulfill({ json: { user_id: user.user_id } });
  });
  await openIdentity(page);
  const landing = [];
  const describe = () => page.evaluate(() => {
    const active = document.activeElement, drawer = document.querySelector('[data-slot="drawer-popup"]');
    const overlay = active?.closest('[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]');
    return { tag: active?.tagName.toLowerCase(), name: (active?.getAttribute('aria-label') || active?.textContent || '').trim().slice(0, 40),
      insideDrawer: !!drawer?.contains(active), onBody: active === document.body, insideDialog: !!overlay, connected: !!active?.isConnected,
      visible: !!active && active !== document.body && !!(active.offsetWidth || active.offsetHeight) };
  });
  const press = async (locator, key = 'Enter') => { await locator.focus(); await page.keyboard.press(key); };
  const confirmDialog = async (title, button = 'Confirm change') => {
    const dialog = page.getByRole('dialog', { name: title, exact: true });
    await expect(dialog).toBeVisible();
    await press(dialog.getByRole('checkbox'), 'Space');
    await press(dialog.getByRole('button', { name: button, exact: true }));
  };
  const settle = async () => {
    await expect(page.locator('[data-slot="dialog-popup"]')).toHaveCount(0);
    await page.waitForTimeout(450);
  };
  const run = async (user, label, act) => {
    const drawer = await openUser(page, user.display_email);
    await act(drawer);
    await settle();
    const where = await describe();
    landing.push({ action: label, ...where });
    expect(where.onBody, `${label}: not on body`).toBe(false);
    expect(where.insideDrawer, `${label}: inside the drawer`).toBe(true);
    expect(where.connected && where.visible, `${label}: on a connected, visible element`).toBe(true);
    await page.keyboard.press('Escape');
    await expect(page.locator('[data-slot="drawer-popup"]')).toHaveCount(0);
  };
  const buttonOf = (drawer, name) => drawer.getByRole('button', { name, exact: true });
  await run(users.delete, 'Delete user… (commit)', async drawer => { await press(buttonOf(drawer, 'Delete user…')); await confirmDialog('Delete user'); });
  await run(users.suspend, 'Suspend user… (commit)', async drawer => { await press(buttonOf(drawer, 'Suspend user…')); await confirmDialog('Suspend user'); });
  await run(users.grant, 'Grant operator access… (Grant)', async drawer => {
    await press(buttonOf(drawer, 'Grant operator access…'));
    const dialog = page.getByRole('dialog', { name: 'Grant operator access', exact: true });
    await dialog.getByRole('textbox', { name: 'Purpose' }).fill('Manage');
    await press(dialog.getByRole('button', { name: 'Grant operator access', exact: true }));
  });
  await run(users.revoke, 'Revoke operator access… (commit)', async drawer => { await press(buttonOf(drawer, 'Revoke operator access…')); await confirmDialog('Revoke operator access'); });
  await run(users.add, 'Add local sign-in (confirm, then hand over)', async drawer => {
    await press(buttonOf(drawer, 'Add local sign-in'));
    await confirmDialog('Add local sign-in');
    const handover = page.getByRole('dialog', { name: 'Hand over this setup access', exact: true });
    await expect(handover).toBeVisible();
    await press(handover.getByRole('checkbox'), 'Space');
    await press(handover.getByRole('button', { name: 'Done', exact: true }));
  });
  await run(users.reset, 'Reset local access… (confirm, then hand over)', async drawer => {
    await press(buttonOf(drawer, 'Reset local access…'));
    await confirmDialog('Reset local access');
    const handover = page.getByRole('dialog', { name: 'Hand over this setup access', exact: true });
    await expect(handover).toBeVisible();
    await press(handover.getByRole('checkbox'), 'Space');
    await press(handover.getByRole('button', { name: 'Done', exact: true }));
  });
  await run(users.disable, 'Disable local sign-in… (commit)', async drawer => { await press(buttonOf(drawer, 'Disable local sign-in…')); await confirmDialog('Disable local sign-in'); });
  await run(users.sessions, 'End all sessions… (commit)', async drawer => { await press(buttonOf(drawer, 'End all sessions…')); await confirmDialog('End all sessions'); });
  await run(users.edit, 'Edit name (Save)', async drawer => {
    await press(buttonOf(drawer, 'Edit name'));
    const dialog = page.getByRole('dialog', { name: 'Edit name', exact: true });
    await dialog.getByRole('textbox', { name: 'Name' }).fill('Edited');
    await press(dialog.getByRole('button', { name: 'Save', exact: true }));
  });
  await run(users.edit, 'Edit email (Save)', async drawer => {
    await press(buttonOf(drawer, 'Edit email'));
    const dialog = page.getByRole('dialog', { name: 'Edit user email', exact: true });
    await dialog.getByRole('textbox', { name: 'Email' }).fill('edited@example.org');
    await press(dialog.getByRole('button', { name: 'Save email', exact: true }));
  });
  fs.writeFileSync(path.join(IDENTITY_2228, 'focus-landing.json'), JSON.stringify(landing, null, 2));
});

// #2228, Dashboard reference gate 2.2: a Users row opens the drawer, so its activation box is a pointer target. Measured at the three
// viewports (the box of the row, which is what a click anywhere on it activates), written for the comparison record.
for (const viewport of views) test(`#2228 a Users row is a 44px pointer target ${viewport.width}`, async ({ page }) => {
  await page.setViewportSize(viewport);
  const state = await portal(page, 'admin', 'light');
  state.view.users.push({ user_id: id(11), display_email: 'camille.durand@lesur.ai', display_name: 'Camille Durand', status: 'active', source: 'local', directory_managed: false,
    deployment_grant_id: null, sign_in: { local: 'active', external: 1 }, effective_rights: [] });
  await openIdentity(page);
  const rows = page.getByRole('table', { name: 'Users', exact: true }).getByRole('row').filter({ hasText: '@' });
  await expect(rows).toHaveCount(state.view.users.length);
  const heights = await rows.evaluateAll(nodes => nodes.map(node => ({ name: node.getAttribute('aria-label'), height: Math.round(node.getBoundingClientRect().height * 10) / 10, width: Math.round(node.getBoundingClientRect().width) })));
  fs.writeFileSync(path.join(IDENTITY_2228, `row-hit-${viewport.width}.json`), JSON.stringify(heights, null, 2));
  expect(heights.length).toBeGreaterThanOrEqual(2);
  for (const row of heights) expect(row.height, `${row.name} at ${viewport.width}`).toBeGreaterThanOrEqual(44);
});

// #2228, Dashboard reference gate 1.1: the screens the issue names as models (the group drawer of #2190 and the Account agent drawer) are
// checked with the same sampler and focus record before they are copied. Recorded only, not asserted as defects: what they do is the subject
// of other tickets (the drawers' animation, their content elements, destructive confirmations).
test('#2228 model check: motion and focus of the group drawer and the Account agent drawer (recorded)', async ({ page }) => {
  test.setTimeout(playwrightTimeout(120_000));
  await page.setViewportSize(views[0]);
  const state = await portal(page, 'admin', 'light');
  await page.route(`${ORIGIN}/api/auth17/browser/access/actions`, route => {
    const request = route.request().postDataJSON().request;
    if (request.tag === 'group_delete') { state.view.groups = []; state.view.memberships = []; }
    return route.fulfill({ json: { status: 'completed' } });
  });
  const record = {};
  const where = () => page.evaluate(() => { const active = document.activeElement, drawer = document.querySelector('[data-slot="drawer-popup"]');
    return { tag: active?.tagName.toLowerCase(), name: (active?.getAttribute('aria-label') || active?.textContent || '').trim().slice(0, 40), insideDrawer: !!drawer?.contains(active), onBody: active === document.body,
      behindOpenDrawer: !!drawer && !drawer.contains(active) && active !== document.body }; });
  await openIdentity(page);
  await page.getByRole('tab', { name: 'Groups', exact: true }).click();
  const groupRow = page.getByRole('table', { name: 'Groups', exact: true }).getByRole('row', { name: 'Research team, open group', exact: true });
  const open = await sampleMotion(page, '[data-slot="drawer-popup"]', () => groupRow.click());
  await expect(page.getByRole('dialog', { name: 'Research team', exact: true })).toBeVisible();
  const close = await sampleMotion(page, '[data-slot="drawer-popup"]', () => page.keyboard.press('Escape'));
  record['group drawer (Escape)'] = { open: summarizeOpen(open), close: summarizeClose(close) };
  await groupRow.click();
  const group = page.getByRole('dialog', { name: 'Research team', exact: true });
  await group.getByRole('button', { name: 'Delete group', exact: true }).focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Remove group', exact: true });
  await dialog.getByRole('checkbox').focus(); await page.keyboard.press('Space');
  await dialog.getByRole('button', { name: 'Confirm change', exact: true }).focus(); await page.keyboard.press('Enter');
  await page.waitForTimeout(700);
  record['group drawer: focus after Delete group (commit)'] = await where();
  await openNav(page, 'Account');
  await page.getByRole('tab', { name: 'Agents', exact: true }).click();
  const manage = page.getByRole('button', { name: 'Manage Research assistant', exact: true });
  const openAgent = await sampleMotion(page, '[data-slot="drawer-popup"]', () => manage.click());
  await expect(page.getByRole('dialog', { name: 'Research assistant', exact: true })).toBeVisible();
  const closeAgent = await sampleMotion(page, '[data-slot="drawer-popup"]', () => page.keyboard.press('Escape'));
  record['Account agent drawer (Escape)'] = { open: summarizeOpen(openAgent), close: summarizeClose(closeAgent) };
  fs.writeFileSync(path.join(IDENTITY_2228, 'model-check.json'), JSON.stringify(record, null, 2));
  fs.writeFileSync(path.join(IDENTITY_2228, 'model-check-raw.json'), JSON.stringify({ groupOpen: open, groupClose: close, agentOpen: openAgent, agentClose: closeAgent }));
});
