import React, { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import {
  Avatar, Badge, Banner, Button, CaretDownIcon, Checkbox, CodeBlock, Dialog, Drawer, DrawerClose, DropdownMenu, DropdownMenuItem, EmptyState, Field, Icon, Input,
  Lozenge, Spinner, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, TruncatedText,
} from '@lesur-ai/hivemind-ui';
import { ConfigSection } from './ConfigurationView.jsx';
import { ActionDialog, nameProblem } from './access-components.jsx';
import { request } from './browserAccess.js';
import { host } from './legacy.js';
import { holdSessionSwitch, lockSessionCookie, sessionRequestsSettled } from './session.js';
import { uuid4 } from './requestId.js';
import './tenants.css';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// The client chooses the new tenant's ID (requestId.js).

// #2191: a status reads as words ("The label must state the status", DESIGN_SYSTEM Lozenge), never the raw value.
const STATES = { active: ['success', 'Active'], suspended: ['neutral', 'Suspended'] };
function TenantState({ value }) {
  const [status, label] = STATES[value] || ['neutral', value ? `${value[0].toUpperCase()}${value.slice(1)}` : 'Unknown'];
  return <Lozenge status={status}>{label}</Lozenge>;
}

// A person is a decorative Avatar beside their name, with the email as secondary text, as the space Overview's
// agent roster draws one (#2191, audit F11). A newcomer this tenant's lists do not name yet shows by user ID. In the
// drawer's narrow column a long name or email is one line cut by the DS TruncatedText (full text on hover or focus).
function TenantPerson({ user, id }) {
  const name = user?.display_name || user?.display_email || id;
  const secondary = user?.display_name && user.display_email !== user.display_name ? user.display_email : null;
  return <span className="hm-tenants-person"><Avatar name={name} size="sm" decorative />
    <span className="hm-tenants-person-name"><strong><TruncatedText>{name}</TruncatedText></strong>
      {secondary && <span className="hm-identity-muted"><TruncatedText>{secondary}</TruncatedText></span>}</span></span>;
}

// Operator-only tenant administration on the store contract (#1727): `GET /tenants` lists every tenant,
// `POST /tenants` takes exactly {operation, tenant_id, name} for create, rename and suspend. The server
// decides each call (operator grant, step-up, default tenant protection). Nothing is retried for the
// person: an unconfirmed result refreshes the list so they can see what happened before acting again.
// #2191: a tenant opens in a drawer (details, Rename, Suspend; the selected tenant's members, D4). The drawer and
// every dialog stay mounted and are driven by `open`, so the design system plays their transitions both ways; the
// last tenant, member or form shown stays rendered while its overlay closes. `status` is the access client's own
// outcome line (refusal, unconfirmed result), drawn inside the open drawer instead of behind it.
export function TenantsPanel({ session, disabled, onBusyChange, users = [], refreshKey, changeMember, onChanged, status }) {
  const [tenants, setTenants] = useState(null);
  const [members, setMembers] = useState([]);
  const [selected, setSelected] = useState(null);
  const [memberForm, setMemberForm] = useState(null);
  const [state, setState] = useState('loading');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState(null);
  const [rename, setRename] = useState(null);
  const [suspend, setSuspend] = useState(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [switchError, setSwitchError] = useState('');
  const [revision, setRevision] = useState(0);
  const inFlight = useRef(false);
  const alive = useRef(true);
  const shown = useRef({ tenant: null, rename: null, suspend: null, member: null });
  // After an action completed from the drawer, focus goes on purpose to a target inside it (dashboard-reference 3.2):
  // the control that opened the action once it is enabled again (the list read that follows disables it for a moment),
  // the members heading once a removed member's row has gone, or the drawer's Close when a suspended tenant's
  // actions have gone. Any key or pointer press of the person, or closing the drawer, ends it: focus is theirs again.
  const focusAfter = useRef(null);
  const content = useRef(null);
  const membersHeading = useRef(null);
  const lock = useTenantSwitch();
  const { choices, failed: choicesFailed } = useTenantChoices(session);
  useEffect(() => () => { alive.current = false; onBusyChange?.(false); }, [onBusyChange]);
  useEffect(() => { onBusyChange?.(busy); }, [busy, onBusyChange]);
  useEffect(() => {
    const controller = new AbortController();
    setState(previous => previous === 'ready' ? 'refreshing' : 'loading');
    void request('tenants', undefined, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setTenants(Array.isArray(result.tenants) ? result.tenants : []);
      // #1768: members and roles of the session's selected tenant only.
      setMembers(Array.isArray(result.members) ? result.members : []); setSelected(result.tenant_id || null); setState('ready');
    }).catch(failure => {
      if (controller.signal.aborted) return;
      // A refusal is the session's; anything else means this deployment does not serve tenants now.
      setTenants(null); setState(failure.refused ? 'refused' : 'unavailable');
    });
    return () => controller.abort();
  }, [revision, refreshKey]);

  // `settled` belongs to the creation dialog, which shows its own refusal; rename and suspend show theirs
  // from `error` inside their dialog, and the screen shows it only once no dialog is open.
  async function change(operation, tenantId, name, settled = null) {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setError(''); setNotice('');
    try {
      await request('tenants', { operation, tenant_id: tenantId, name });
      if (!alive.current) return;
      settled?.({ refused: false });
      setNotice(operation === 'create' ? `Tenant ${name} created. You are its first manager; switch to it from the tenant menu under your name to work in it.` : operation === 'rename' ? `Tenant renamed to ${name}.` : 'Tenant suspended.');
      focusAfter.current = { target: operation === 'rename' ? () => footerButton('Rename tenant…') : operation === 'suspend' ? () => footerButton('Close') : null };
      setRename(null); setSuspend(null); setAcknowledged(false);
      // A new tenant is a new membership, a renamed one a new name: the menu's tenant choices are read again.
      reloadTenantChoices();
      onChanged?.();
    } catch (failure) {
      if (!alive.current) return;
      if (failure.refused) { if (settled) settled({ refused: true, message: failure.message }); else setError(failure.message); }
      else {
        settled?.({ refused: false }); setRename(null); setSuspend(null);
        setError('The result could not be confirmed. The list was refreshed: check it before trying again.');
      }
    } finally {
      inFlight.current = false;
      if (alive.current) { setBusy(false); setRevision(old => old + 1); }
    }
  }

  const locked = disabled || busy || state === 'loading';
  const current = selected || session?.tenant_id || null;
  const rows = tenants || [];
  const currentName = rows.find(row => row.tenant_id === current)?.name || 'the current tenant';
  const user = id => users.find(row => row.user_id === id);
  const email = id => user(id)?.display_email || id;
  const memberIds = new Set(members.map(member => member.user_id));
  const roleOptions = [{ value: 'member', label: 'Member' }, { value: 'manager', label: 'Manager' }];
  const reasonField = { name: 'reason', label: 'Reason (recorded in the audit)', maxLength: 512 };
  // Every membership change is an access action: a refusal stays in its dialog, an unconfirmed result is
  // retried from the access client's own notice, and the list reloads with the access view.
  const member = (value, settled) => changeMember(value, settled);

  // What each overlay draws: the open item, else the last one, until it has finished closing.
  const openTenant = state === 'ready' || state === 'refreshing' ? rows.find(row => row.tenant_id === openId) : undefined;
  if (openTenant) shown.current.tenant = openTenant;
  if (rename) shown.current.rename = rename;
  if (suspend) shown.current.suspend = suspend;
  if (memberForm) shown.current.member = memberForm;
  const tenant = openTenant ?? shown.current.tenant;
  const renameShown = rename ?? shown.current.rename;
  const suspendShown = suspend ?? shown.current.suspend;
  const memberShown = memberForm ?? shown.current.member;
  const isCurrent = !!tenant && tenant.tenant_id === current;
  const drawerOpen = !!openTenant;
  const shownMembers = useRef(members);
  shownMembers.current = members;
  const popup = () => content.current?.closest('[data-slot="drawer-popup"]') ?? null;
  const footerButton = label => [...popup()?.querySelectorAll('[data-slot="drawer-footer"] button') ?? []].find(button => button.textContent === label) ?? null;
  // A removed member's row goes with the next read; whatever then holds focus (the layer's fallback may pick the next
  // row's button), it moves to the members heading. Otherwise focus moves only once it has left the drawer's content
  // (to the page, the row behind the drawer or the popup itself), to the action's own control, else Close.
  useDrawerFocus(drawerOpen, content, inside => {
    const after = focusAfter.current;
    if (!after?.target || (after.gone ? shownMembers.current.some(row => row.user_id === after.gone) : inside)) return null;
    const target = after.target() ?? footerButton('Close');
    if (!target?.isConnected || target.disabled) return null;
    // Kept, as "only once focus has left the drawer's content", until the person acts: the dialog's own return of
    // focus to its removed trigger can still run after this move and drop focus again.
    focusAfter.current = { target: () => target };
    return target;
  });
  useEffect(() => {
    const cancel = () => { focusAfter.current = null; };
    document.addEventListener('keydown', cancel, true); document.addEventListener('pointerdown', cancel, true);
    return () => { document.removeEventListener('keydown', cancel, true); document.removeEventListener('pointerdown', cancel, true); };
  }, []);
  function openRow(row) { setError(''); setNotice(''); setSwitchError(''); focusAfter.current = null; setOpenId(row.tenant_id); }
  function closeDrawer() { setOpenId(null); setRename(null); setSuspend(null); setMemberForm(null); focusAfter.current = null; }
  const outcome = <>{status}{error && !rename && !suspend && <Banner status="danger" title="Not changed" announce>{error}</Banner>}
    {notice && <p role="status">{notice}</p>}</>;
  const memberUser = memberShown && user(memberShown.row.user_id);
  const membership = tenant && choices?.some(choice => choice.tenant_id === tenant.tenant_id);

  return <>
    {!drawerOpen && outcome}
    <ConfigSection title="All tenants" description="A tenant isolates its spaces, projects, groups, grants and agents. People and identity providers are shared by the deployment; a session works in one tenant at a time. Open a tenant to rename, suspend or manage it."
      action={state === 'ready' || state === 'refreshing' ? <ActionDialog title="Create tenant" primary busy={locked}
        description="Creates an active tenant with you as its first manager. It starts with no spaces and no other members."
        fields={[{ name: 'name', label: 'Tenant name', maxLength: 128, validate: nameProblem }]}
        onSubmit={(values, settled) => {
          const name = values.name.trim();
          if (!name) { settled({ refused: true, message: 'Enter a tenant name.' }); return undefined; }
          return change('create', uuid4(), name, settled);
        }} /> : null}>
      {state === 'loading' ? <p role="status"><Spinner decorative size="sm" /> Loading tenants…</p>
        : state === 'refused' ? <Banner status="warning" title="Tenant administration refused">Your current session does not authorize tenant administration. Sign in again or contact an operator.</Banner>
        : state === 'unavailable' ? <Banner status="information" title="Tenants are unavailable">This deployment does not serve tenant administration right now. Tenants need the authority store; nothing has changed.</Banner>
        : !rows.length ? <EmptyState headingLevel={3} title="No tenants" description="This deployment has no tenant yet." />
        : <div className="hm-identity-table hm-tenants-table"><Table aria-label="Tenants"><TableHeader><TableRow>
          <TableHead>Tenant</TableHead><TableHead>State</TableHead>
        </TableRow></TableHeader><TableBody>{rows.map(row => <TableRow key={row.tenant_id} selected={row.tenant_id === openTenant?.tenant_id}
          aria-label={`${row.name}, open tenant`} onActivate={() => openRow(row)}>
          <TableCell><span className="hm-identity-inline"><strong>{row.name}</strong>{row.tenant_id === current ? <Badge>Current</Badge> : null}</span>
            <small className="hm-identity-muted hm-identity-id">{row.tenant_id}</small></TableCell>
          <TableCell><TenantState value={row.status} /></TableCell>
        </TableRow>)}</TableBody></Table></div>}
    </ConfigSection>
    <Drawer open={drawerOpen} title={tenant?.name ?? ''} closeLabel="Close tenant drawer"
      description={isCurrent ? 'The tenant you work in: details and members' : 'Details. You work in another tenant now.'}
      onOpenChange={open => { if (!open && !busy) closeDrawer(); }}
      footer={tenant && <>
        {/* DESIGN_SYSTEM Dialog/Drawer: the safe action first, the danger action last. */}
        <DrawerClose disabled={busy}>Close</DrawerClose>
        {tenant.status === 'active' && <Button disabled={locked} onClick={() => { setError(''); setRename(tenant); }}>Rename tenant…</Button>}
        {/* A session cannot suspend the tenant it works in; the server also protects the default tenant. */}
        {tenant.status === 'active' && !isCurrent && <Button variant="danger" disabled={locked}
          onClick={() => { setError(''); setAcknowledged(false); setSuspend(tenant); }}>Suspend tenant…</Button>}
      </>}>
      {tenant && <div ref={content} className="hm-identity-stack hm-account-agent-drawer">
        {drawerOpen && outcome}
        <section aria-label="Tenant details">
          <div className="hm-account-agent-toolbar"><div>
            <span className="hm-identity-muted">State</span>
            <div className="hm-identity-inline"><TenantState value={tenant.status} />{isCurrent && <Badge>Current</Badge>}</div>
          </div></div>
          {/* An identifier with its copy action is the DS CodeBlock ("read-only code or identifiers"). */}
          <CodeBlock className="hm-tenants-id" code={tenant.tenant_id} label="Tenant ID" title="Tenant ID" copyLabel="Copy tenant ID" />
        </section>
        <section className="hm-identity-stack" aria-label="Members">
          <div className="hm-account-agent-toolbar">
            <h3 ref={membersHeading} tabIndex={-1}>Members</h3>
            {isCurrent && <ActionDialog title="Add member" busy={locked}
              description={`Adds a person to ${currentName}. It grants no space access by itself. This tenant's lists only show its own members: copy the person's user ID from Users details in a tenant they belong to.`}
              fields={[{ name: 'user', label: 'User ID', maxLength: 64 }, { name: 'role', label: 'Role', options: roleOptions, default: 'member' }, reasonField]}
              onSubmit={(values, settled) => {
                // The server decides who may join (active or pending user, active tenant); the client only checks the shape.
                const id = values.user.trim().toLowerCase();
                if (!UUID.test(id)) { settled({ refused: true, message: 'Enter the person\'s user ID, a UUID such as 00000000-0000-4000-8000-000000000000.' }); return undefined; }
                if (memberIds.has(id)) { settled({ refused: true, message: 'This person is already a member. Use their row to change the role.' }); return undefined; }
                return member({ tag: 'tenant_member_add', user_id: id, role: values.role, reason: values.reason.trim() }, result => {
                  if (!result.refused) focusAfter.current = { target: () => content.current?.querySelector('[aria-label="Members"] .hm-account-agent-toolbar button') ?? null };
                  settled(result);
                });
              }} />}
          </div>
          {isCurrent ? <>
            <p className="hm-identity-muted">Each member is a manager or a member of this tenant. Switch tenants to manage another tenant's members.</p>
            {!members.length ? <EmptyState headingLevel={3} title="No members" description="Nobody belongs to this tenant yet." />
              : <div className="hm-identity-table"><Table aria-label="Tenant members"><TableHeader><TableRow>
                <TableHead>Person</TableHead><TableHead>Role</TableHead><TableHead>Actions</TableHead>
              </TableRow></TableHeader><TableBody>{members.map(row => <TableRow key={row.user_id}>
                <TableCell><TenantPerson user={user(row.user_id)} id={row.user_id} /></TableCell>
                <TableCell><span className="hm-tenants-role"><Badge>{row.role === 'manager' ? 'Manager' : 'Member'}</Badge></span></TableCell>
                <TableCell><DropdownMenu align="end" trigger={<Button size="sm" aria-label={`Actions for ${email(row.user_id)}`}>Actions</Button>}>
                  <DropdownMenuItem disabled={locked} onClick={() => setMemberForm({ kind: 'role', row })}>{row.role === 'manager' ? 'Make member…' : 'Make manager…'}</DropdownMenuItem>
                  <DropdownMenuItem variant="danger" disabled={locked} onClick={() => setMemberForm({ kind: 'remove', row })}>Remove from tenant…</DropdownMenuItem>
                </DropdownMenu></TableCell>
              </TableRow>)}</TableBody></Table></div>}
          </> : <>
            {/* D4: members are administered for the selected tenant only; another tenant's are never read here. */}
            <p className="hm-identity-muted">Members are managed from the tenant you work in, one tenant at a time.</p>
            {tenant.status !== 'active' ? <p className="hm-identity-muted">This tenant is suspended: nobody can switch to it.</p>
              : choicesFailed ? <Banner status="warning" title="Tenants unavailable" actions={retryChoices}>Your tenants could not be read, so this switch cannot be offered yet. Nothing has changed.</Banner>
              : !choices ? <p role="status"><Spinner decorative size="sm" /> Checking your tenants…</p>
              : membership ? <div className="hm-identity-actions">
                <Button disabled={disabled || lock.pending || lock.blocked} onClick={async () => {
                  setSwitchError('');
                  const result = await switchTenant(tenant.tenant_id);
                  if (alive.current && result?.message) setSwitchError(result.message);
                }}>{lock.pending ? <><Spinner decorative size="sm" /> Switching…</> : `Switch to ${tenant.name}`}</Button>
                <span className="hm-identity-muted">The page reloads in {tenant.name}.</span>
              </div>
              : <p className="hm-identity-muted">You are not a member of {tenant.name}, so you cannot switch to it. An operator working in {tenant.name} can add you.</p>}
            {switchError && <Banner status="danger" title="Not switched" announce>{switchError}</Banner>}
          </>}
        </section>
      </div>}
      {/* Dialogs over the drawer: mounted with it and driven by `open`, so they fade in and out. */}
      <RenameTenantDialog open={!!rename} tenant={renameShown} busy={busy} error={rename ? error : ''}
        onClose={() => { if (!busy) setRename(null); }} onSubmit={name => change('rename', renameShown.tenant_id, name)} />
      <Dialog open={!!suspend} onOpenChange={open => { if (!open && !busy) setSuspend(null); }} title="Suspend tenant"
        description={suspendShown ? `${suspendShown.name}: its spaces, grants and agents stop being reachable through it. Stored data is retained. Suspension cannot be undone from this screen.` : ''}
        footer={<><Button disabled={busy} onClick={() => setSuspend(null)}>Cancel</Button>
          <Button variant="danger" disabled={busy || !acknowledged || !suspend} onClick={() => void change('suspend', suspend.tenant_id, null)}>Suspend tenant</Button></>}>
        <Checkbox label="I understand members lose access through this tenant" checked={acknowledged} onCheckedChange={setAcknowledged} disabled={busy} />
        {error && suspend && <Banner status="danger" title="Not suspended" announce>{error}</Banner>}
      </Dialog>
      <MemberDialog open={!!memberForm} form={memberShown} label={memberShown ? memberUser?.display_email || memberShown.row.user_id : ''} tenantName={currentName} busy={locked}
        onClose={() => setMemberForm(null)}
        onSubmit={(values, settled) => {
          const { kind, row } = memberShown;
          return member(kind === 'remove'
            ? { tag: 'tenant_member_remove', user_id: row.user_id, reason: values.reason }
            : { tag: 'tenant_member_add', user_id: row.user_id, role: row.role === 'manager' ? 'member' : 'manager', reason: values.reason }, result => {
            if (!result.refused) {
              const label = `Actions for ${email(row.user_id)}`;
              focusAfter.current = kind === 'remove' ? { target: () => membersHeading.current, gone: row.user_id }
                : { target: () => [...content.current?.querySelectorAll('button[aria-label]') ?? []].find(button => button.getAttribute('aria-label') === label) ?? null };
              setMemberForm(null);
            }
            settled(result);
          });
        }} />
    </Drawer>
  </>;
}

// A dialog that stays mounted starts each opening from the item it opens on: its fields are reset when `open`
// turns true, during that render, so no earlier value or refusal flashes in.
function useOpening(open, reset) {
  const [opened, setOpened] = useState(open);
  if (open !== opened) { setOpened(open); if (open) reset(); }
}

function RenameTenantDialog({ open, tenant, busy, error, onClose, onSubmit }) {
  const formId = useId();
  const [name, setName] = useState(tenant?.name ?? '');
  useOpening(open, () => setName(tenant?.name ?? ''));
  const trimmed = name.trim();
  const problem = nameProblem(name);
  const ready = open && !!trimmed && trimmed !== tenant?.name && !problem;
  return <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }} title="Rename tenant" description={tenant ? `Current name: ${tenant.name}` : ''}
    footer={<><Button disabled={busy} onClick={onClose}>Cancel</Button>
      <Button variant="primary" type="submit" form={formId} disabled={busy || !ready}>Rename tenant</Button></>}>
    <form id={formId} className="hm-identity-dialog-form" onSubmit={event => { event.preventDefault(); if (ready) void onSubmit(trimmed); }}>
      <Field label="New name" required error={problem || undefined}><Input value={name} maxLength={128} disabled={busy} onChange={event => setName(event.target.value)} /></Field>
      {error && <Banner status="danger" title="Not renamed" announce>{error}</Banner>}
    </form>
  </Dialog>;
}

// Change role and Remove from tenant: a reason recorded in the audit, and for a removal the acknowledgement of
// its consequences before anything is sent. A refusal stays in the dialog; any other outcome closes it.
function MemberDialog({ open, form, label, tenantName, busy, onClose, onSubmit }) {
  const formId = useId();
  const [reason, setReason] = useState('');
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useOpening(open, () => { setReason(''); setAcknowledged(false); setError(''); });
  const remove = form?.kind === 'remove';
  const lock = busy || pending;
  async function send(event) {
    event.preventDefault();
    if (lock || !open) return;
    if (remove && !acknowledged) { setError('Confirm that this person loses access through this tenant.'); return; }
    setPending(true); setError('');
    try { await onSubmit({ reason: reason.trim() }, result => { if (result.refused) setError(result.message); }); }
    catch (_) { setError('The request could not be sent. Check the current state before trying again.'); }
    finally { setPending(false); }
  }
  const role = form?.row.role === 'manager' ? 'member' : 'manager';
  return <Dialog open={open} onOpenChange={next => { if (!next && !pending) onClose(); }} title={remove ? 'Remove from tenant' : 'Change role'}
    description={!form ? '' : remove
      ? `${label} loses ${tenantName}: their sessions in it end, their grants and group memberships there are revoked and the agents they own there are suspended. Stored data is retained.`
      : `${label} becomes a ${role} of ${tenantName}.`}
    footer={<><Button disabled={pending} onClick={onClose}>Cancel</Button>
      <Button type="submit" form={formId} variant={remove ? 'danger' : 'primary'} disabled={lock}>
        {pending ? <><Spinner decorative size="sm" /> Sending…</> : remove ? 'Remove from tenant' : role === 'manager' ? 'Make manager' : 'Make member'}</Button></>}>
    <form id={formId} className="hm-identity-dialog-form" onSubmit={event => void send(event)}>
      <Field name="reason" label="Reason (recorded in the audit)" required disabled={lock}>
        <Input maxLength={512} value={reason} onChange={event => setReason(event.target.value)} /></Field>
      {remove && <Checkbox label="I understand this person loses access through this tenant" checked={acknowledged} disabled={lock} onCheckedChange={setAcknowledged} />}
      {error && <Banner status="danger" title="Not changed" announce>{error}</Banner>}
    </form>
  </Dialog>;
}

// While the drawer is open, a removing action can take away the element that holds focus. The dialog that ran it
// then returns focus to a trigger that no longer exists, and the browser or the overlay layer leaves focus on the
// page, behind the modal drawer on the row that opened it, or on a neighbour (measured). Whenever nothing is open
// over the drawer, `next(inside)` (inside: focus is within the drawer's content) names the element to focus, or
// nothing unless such an action just settled, so ordinary focus is never moved.
// Memory Operations (#2195) places focus after its drawer actions the same way.
const LAYERS = '[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"], [role="menu"], [role="listbox"]';
export function useDrawerFocus(open, content, next) {
  const latest = useRef(next);
  latest.current = next;
  useEffect(() => {
    if (!open) return undefined;
    let frame = 0;
    const check = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const active = document.activeElement;
        const panel = content.current;
        if (!panel?.isConnected || document.querySelector(LAYERS)) return;
        const popup = panel.closest('[data-slot="drawer-popup"]');
        latest.current(!!active && active !== popup && !!popup?.contains(active))?.focus();
      });
    };
    // A removed row or popup, and a control enabled again once the list read has settled.
    const observer = new MutationObserver(check);
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
    document.addEventListener('focusout', check);
    document.addEventListener('focusin', check);
    return () => {
      cancelAnimationFrame(frame); observer.disconnect();
      document.removeEventListener('focusout', check); document.removeEventListener('focusin', check);
    };
  }, [open, content]);
}

// R4-1: a pending switch belongs to the browser session, not to the screen that started it. Until it settles
// (a refusal releases it; anything else reloads the page), in-app links, the shell's Refresh and Back/Forward
// are held: no screen is rebuilt, and no read or action starts, while the session cookie may be rotating.
// It is the session's cookie-mutation lock (as sign-in and sign-out), so activity renewal and sign-out wait too.
let tenantSwitch = { pending: false, held: false, blocked: false };
const switchListeners = new Set();
function publishSwitch(next) { tenantSwitch = { ...tenantSwitch, ...next }; switchListeners.forEach(listener => listener()); }
function holdLink(event) {
  const link = event.target instanceof Element ? event.target.closest('a[href^="#/"], #portalRefresh') : null;
  if (!link) return;
  event.preventDefault(); event.stopPropagation(); publishSwitch({ held: true });
}

// #2191: the switcher lives in the sidebar, outside the screens. A screen whose work must finish before a switch
// (the access client: an operation in flight, a one-time secret, an unconfirmed result, an Account security step)
// registers a guard: `blocked` (the screen's last rendered state, published to the switcher to disable it) and
// `claim`/`release`, which take and give back the screen's own in-flight flag with the switch, as its on-screen
// switcher did (#1740 R2). A claim is all-or-nothing: one refusing guard releases what the others took.
const switchGuards = new Map();
let claimedGuards = [];
function publishGuards() {
  const blocked = [...switchGuards.values()].some(guard => guard.current.blocked);
  if (blocked !== tenantSwitch.blocked) publishSwitch({ blocked });
}
export function useTenantSwitchGuard(blocked, { claim, release }) {
  const id = useId();
  const guard = useRef(null);
  guard.current = { blocked, claim, release };
  useEffect(() => { switchGuards.set(id, guard); publishGuards(); }, [id, blocked]);
  useEffect(() => () => { switchGuards.delete(id); publishGuards(); }, [id]);
}

let releaseSession = null;
let releaseCookie = null;
export async function claimTenantSwitch() {
  if (tenantSwitch.pending) return false;
  const guards = [...switchGuards.values()].map(guard => guard.current);
  if (guards.some(guard => guard.blocked)) return false;
  const taken = [];
  const giveBack = () => { taken.forEach(guard => guard.release?.()); return false; };
  for (const guard of guards) { if (guard.claim && !guard.claim()) return giveBack(); taken.push(guard); }
  if (host && !host.session.beginCookieMutation()) return giveBack();
  claimedGuards = taken;
  document.addEventListener('click', holdLink, true);
  // Back and Forward cannot be cancelled: the shell's session owner restores the URL instead of dispatching
  // it, and defers session reconciliation, so sign-in never opens over a pending switch.
  releaseSession = holdSessionSwitch(() => publishSwitch({ held: true }));
  publishSwitch({ pending: true, held: false });
  // R6, R7: a renewal sent before the claim, in this tab or another, may still answer with the old session's
  // cookie. The switch waits for it, and holds the cross-tab cookie lock until it settles or the page reloads.
  await sessionRequestsSettled();
  releaseCookie = await lockSessionCookie();
  return true;
}
export function releaseTenantSwitch() {
  document.removeEventListener('click', holdLink, true);
  host?.session.endCookieMutation();
  releaseCookie?.(); releaseCookie = null;
  releaseSession?.(); releaseSession = null;
  claimedGuards.forEach(guard => guard.release?.()); claimedGuards = [];
  publishSwitch({ pending: false, held: false });
}
export const tenantSwitchPending = () => tenantSwitch.pending;
const subscribeSwitch = listener => { switchListeners.add(listener); return () => switchListeners.delete(listener); };
export const useTenantSwitch = () => useSyncExternalStore(subscribeSwitch, () => tenantSwitch);

// Selection rotates the session cookie server side, so the page reloads on the new session; the lock stays claimed
// through the reload, so nothing else may start on the old session. Returns `{ message }` for the person, or
// nothing when the switch could not start (another one, or a screen's work, holds it).
export async function switchTenant(tenantId) {
  if (!await claimTenantSwitch()) return undefined;
  try { await request('tenant', { tenant_id: tenantId }); window.location.reload(); return undefined; }
  catch (failure) {
    // R3-1: only a definitive refusal leaves the session unchanged. Any other failure may follow a committed
    // rotation (its cookies already applied), so the lock is kept and the page reloads on whatever session
    // the browser now holds: the screen never shows one tenant while requests act in another.
    if (!failure.refused) { window.location.reload(); return { message: 'The switch could not be confirmed. Reloading to show the tenant this session uses.' }; }
    releaseTenantSwitch();
    return { message: failure.message };
  }
}

// R1-F1: a store session works in one tenant. A person with several memberships signs in without one (the sign-in
// selects only a unique active membership); creating a tenant adds a membership. Their memberships (`GET
// /browser/tenant`) are read per person and tenant and shared by the menu and the Tenants screen; the access screens
// read them again whenever they mount or refresh, as their own switcher did (R1-F1 of PR #2280). A read that fails is
// kept apart from a confirmed empty list: it offers a retry and is tried again by the next screen or refresh, instead of
// claiming the person belongs to no tenant.
const isStoreSession = identity => !!identity && (typeof identity.tenant_selected === 'boolean'
  || (identity.tenant_selected === undefined && Object.hasOwn(identity, 'tenant_id')));
let tenantChoices = { key: null, choices: null, failed: false };
let choicesLoading = null;
const choiceListeners = new Set();
function loadTenantChoices(key) {
  choicesLoading?.controller.abort();
  const controller = new AbortController();
  choicesLoading = { key, controller };
  const settle = (choices, failed) => {
    if (controller.signal.aborted) return;
    choicesLoading = null; tenantChoices = { key, choices, failed };
    choiceListeners.forEach(listener => listener());
  };
  void request('tenant', undefined, controller.signal).then(result => settle(Array.isArray(result.tenants) ? result.tenants : [], false))
    .catch(() => settle(null, true));
}
export function reloadTenantChoices() {
  const key = choicesLoading?.key ?? tenantChoices.key;
  // Never while a switch is pending: the session cookie may be rotating, and the page reloads anyway.
  if (key && !tenantSwitch.pending) loadTenantChoices(key);
}
// The access screens (Account, Identity & Groups, Tenants) read the choices again when they mount and on each refresh.
export function useTenantChoicesRefresh(revision) {
  useEffect(() => { reloadTenantChoices(); }, [revision]);
}
const subscribeChoices = listener => { choiceListeners.add(listener); return () => choiceListeners.delete(listener); };
// `{ choices, failed }`: the person's memberships (null until read, or when the last read failed) and whether it failed.
function useTenantChoices(identity) {
  const key = isStoreSession(identity) ? `${identity.user_id}:${identity.tenant_id ?? ''}` : null;
  const snapshot = useSyncExternalStore(subscribeChoices, () => tenantChoices);
  useEffect(() => {
    if (key && (tenantChoices.key !== key || tenantChoices.failed) && choicesLoading?.key !== key) loadTenantChoices(key);
  }, [key]);
  return key && snapshot.key === key ? snapshot : { choices: null, failed: false };
}
const retryChoices = <Button variant="ghost" size="sm" onClick={reloadTenantChoices}>Retry</Button>;

// #2191: the tenant switcher of the sidebar footer, under the person's name (DESIGN_SYSTEM "AppShell and Sidebar":
// the footer holds the account control). The design system has no account or tenant switcher, so this composes
// its documented parts: a DropdownMenu of actions on a Button trigger, one item per tenant to switch to. One tenant
// only: its name, nothing to choose. None selected: the menu offers every membership; none at all: a warning.
export function TenantMenu({ identity }) {
  const lock = useTenantSwitch();
  const { choices, failed } = useTenantChoices(identity);
  // A refusal belongs to the session it was given to: once the shell follows another person or tenant, it is gone.
  const key = `${identity?.user_id}:${identity?.tenant_id ?? ''}`;
  const [refusal, setRefusal] = useState(null);
  const error = refusal?.key === key ? refusal.message : '';
  const setError = message => setRefusal(message ? { key, message } : null);
  if (!isStoreSession(identity)) return null;
  const current = identity.tenant_selected === false ? null : identity.tenant_id || null;
  const name = identity.tenant_name || choices?.find(choice => choice.tenant_id === current)?.name || 'Unnamed tenant';
  const others = (choices || []).filter(choice => choice.tenant_id !== current);
  async function select(tenantId) {
    setError('');
    const result = await switchTenant(tenantId);
    if (result?.message) setError(result.message);
  }
  let control;
  if (current && !others.length) control = <>
    <span className="hm-tenant-menu-name" title={name}>{name}</span>
    {failed && <span className="hm-tenant-menu-retry"><span className="hm-shell-muted">Your other tenants could not be read.</span>{retryChoices}</span>}</>;
  else if (failed) control = <Banner status="warning" title="Tenants unavailable" actions={retryChoices}>Your tenants could not be read. Nothing has changed.</Banner>;
  else if (!choices) control = <span className="hm-shell-muted" role="status">Checking your tenants…</span>;
  else if (!others.length) control = <Banner status="warning" title="No tenant available">You belong to no active tenant. Ask an operator to add you to one.</Banner>;
  else control = <DropdownMenu side="top" disabled={lock.pending || lock.blocked} trigger={<Button className={current ? 'hm-tenant-menu-trigger hm-tenant-menu-overhang' : 'hm-tenant-menu-trigger'} variant={current ? 'ghost' : 'secondary'} size="sm"
    aria-label={lock.pending ? undefined : current ? `Tenant ${name}, switch tenant` : 'Choose a tenant'}>
    {lock.pending ? <><Spinner decorative size="sm" /> Switching…</>
      : <><span className="hm-tenant-menu-name">{current ? name : 'Choose a tenant'}</span><Icon icon={CaretDownIcon} /></>}</Button>}>
    {others.map(choice => <DropdownMenuItem key={choice.tenant_id} label={choice.name} onClick={() => void select(choice.tenant_id)}>{choice.name}</DropdownMenuItem>)}
  </DropdownMenu>;
  return <div className="hm-tenant-menu" role="group" aria-label="Tenant">
    <span className="hm-shell-muted" aria-hidden="true">Tenant</span>
    {control}
    {error && <Banner status="danger" title="Not switched" announce>{error}</Banner>}
  </div>;
}
