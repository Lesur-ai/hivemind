import React, { useId, useRef, useState } from 'react';
import { Banner, Button, Checkbox, CheckboxGroup, Dialog, Field, Input, Lozenge, Spinner } from '@lesur-ai/hivemind-ui';
import { request } from './browserAccess.js';
import { failureMessage, localCall } from './localAuth.js';
import { uuid4 } from './requestId.js';

// Sign-in methods of one user, from the shared access view: status words only, never credential material.
// A pending local setup is not signed-in access: it cannot open the Portal until the person finishes it.
// `inline` lays the statuses side by side (the user drawer, as in its validated mock); the table keeps them stacked.
export function SignInMethods({ row, inline = false }) {
  const local = row.sign_in?.local, external = row.sign_in?.external ?? 0;
  const items = [];
  if (local === 'active') items.push(<Lozenge key="local" status="success">Local password + TOTP</Lozenge>);
  else if (local === 'setup') items.push(<Lozenge key="local" status="warning">Local setup pending</Lozenge>);
  else if (local === 'disabled') items.push(<Lozenge key="local" status="neutral">Local disabled</Lozenge>);
  if (external > 0) items.push(<Lozenge key="oidc" status="success">{external > 1 ? `OIDC ×${external}` : 'OIDC'}</Lozenge>);
  return <span className={inline ? 'hm-identity-inline' : 'hm-local-methods'}>{items.length ? items : <Lozenge status="neutral">No sign-in method</Lozenge>}</span>;
}

const CONFIRM = {
  reset: ['Reset local access', 'The password, authenticator, recovery codes and local sessions of this user stop working now. They get a new setup access and choose a new password. Grants and OIDC sign-in are kept.'],
  disable: ['Disable local sign-in', 'This user can no longer sign in with a local password, and their local sessions end now. Grants and OIDC sign-in are kept.'],
  // Both send `bind`, which revokes any unused setup access of that user. This list may be stale (another
  // operator may have issued one since), so every bind is acknowledged first and says so. A live setup is
  // never replaced through `reset`: if the person finished setup meanwhile, the server refuses `bind` instead
  // of erasing their new password and authenticator.
  add: ['Add local sign-in', 'Issues a one-use setup access. Any unused one issued earlier stops working.'],
  replace: ['Replace setup access', 'Issues a new setup access. The current one stops working, even if already handed over.'],
};
const BIND = new Set(['add', 'replace']);

// #3326: the groups chosen in Create local user are joined after the creation, one at a time, each through the
// request the group drawer's Add member sends (route `members`): the server checks and audits each one as it does
// there. A refusal (the group is gone, the right is no longer held, the confirmation expired) and an outcome that
// never came back are both "not added"; neither is retried here, and no confirmation prompt opens over the dialogs.
const MEMBERSHIP_TIMEOUT_MS = 15000;
const MEMBERSHIP_PURPOSE = 'Chosen when the user was created';
async function joinGroups(userId, groups) {
  const outcome = { added: [], refused: [], unconfirmed: [] };
  for (const group of groups) {
    let result;
    try {
      result = typeof userId === 'string' ? await request('access/actions', { parent_request_id: uuid4(), route: 'members', request: {
        group_id: group.group_id, member_kind: 'user', member_id: userId, expected_association_revision: null, purpose: MEMBERSHIP_PURPOSE,
      } }, AbortSignal.timeout(MEMBERSHIP_TIMEOUT_MS), () => {}) : null;
    } catch (failure) {
      outcome[failure?.refused ? 'refused' : 'unconfirmed'].push(group.display_name);
      continue;
    }
    outcome[result?.status === 'committed' ? 'added' : 'unconfirmed'].push(group.display_name);
  }
  return outcome;
}

// The groups of a creation, as the hand-over dialog states them: a complete success only when every one was added.
function GroupsOutcome({ added, refused, unconfirmed }) {
  const names = list => list.join(', ');
  if (!refused.length && !unconfirmed.length) {
    return <Banner status="success" title={added.length > 1 ? 'Added to its groups' : 'Added to its group'} announce>Member of {names(added)}.</Banner>;
  }
  return <Banner status="warning" title="Not added to every group" announce>
    {refused.length > 0 && <p>Not added to {names(refused)}: the change was refused.</p>}
    {unconfirmed.length > 0 && <p>Not confirmed for {names(unconfirmed)}: open the group and check its members before adding them again.</p>}
    {/* Only this creation's confirmed additions are stated, never "no group": an unconfirmed addition may have been
        written, and a refused one may be a duplicate of another operator's (#3473). */}
    <p>{added.length > 0 ? `Member of ${names(added)}. ` : 'No membership confirmed. '}Add the missing memberships from each group’s drawer.</p>
  </Banner>;
}

// Operator-only account changes over the closed #1597 interface, authorised by the operator's own browser
// session. Every change from a row is confirmed first; bind and create hand over a one-use setup access shown
// once.
export function useLocalAccounts(onChanged) {
  const [pending, setPending] = useState(false);
  // 'groups' while a creation adds the user to the groups chosen (#3326): the creation itself is done.
  const [phase, setPhase] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [confirmation, setConfirmation] = useState(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [access, setAccess] = useState(null);
  const [handedOver, setHandedOver] = useState(false);
  const [copied, setCopied] = useState(false);
  // The creation dialog's open state lives here so the Users section does not repeat its refusal.
  const [creating, setCreating] = useState(false);
  const busy = useRef(false);

  // `accepted` runs before a one-time setup access opens (a creation dialog closes first). `groups` (creation only,
  // #3326) are joined once the user exists, before that dialog closes; the setup access is handed over either way.
  async function submit(mode, account, email, accepted = () => {}, groups = []) {
    if (busy.current) return;
    busy.current = true; setPending(true); setError(''); setNotice('');
    try {
      const result = await localCall('accounts', { mode, account });
      if (!result.ok) { setError(failureMessage(result, 'accounts')); return false; }
      let joined = null;
      if (mode === 'create' && groups.length) { setPhase('groups'); joined = await joinGroups(result.data.user_id, groups); }
      setConfirmation(null); setAcknowledged(false); accepted();
      if (result.data.access) { setHandedOver(false); setCopied(false); setAccess({ value: result.data.access, email, mode, groups: joined }); }
      else setNotice(mode === 'disable' ? `Local sign-in disabled for ${email}.` : 'Done.');
      onChanged?.();
      return true;
    } finally { busy.current = false; setPending(false); setPhase(''); }
  }

  const ask = (mode, row) => {
    setError(''); setNotice('');
    setAcknowledged(false); setConfirmation({ mode, row });
  };
  const closeAccess = () => setAccess(null);
  const clear = () => { setError(''); setNotice(''); };
  // A confirmation not yet sent is dropped when the screen that asked it goes away (the user drawer closes);
  // one in flight stays, its outcome still has to be shown.
  const cancel = () => { if (!busy.current) setConfirmation(null); };

  const dialogs = <>
    <Dialog open={!!confirmation} onOpenChange={open => { if (!pending && !open) setConfirmation(null); }}
      title={confirmation ? CONFIRM[confirmation.mode][0] : 'Confirm change'} description={confirmation ? `${confirmation.row.display_email}. ${CONFIRM[confirmation.mode][1]}` : ''}
      footer={<><Button disabled={pending} onClick={() => setConfirmation(null)}>Cancel</Button>
        <Button variant={confirmation?.mode === 'add' ? 'primary' : 'danger'} disabled={pending || !acknowledged} onClick={() => void (BIND.has(confirmation.mode)
          ? submit('bind', { email: confirmation.row.display_email, user_id: confirmation.row.user_id }, confirmation.row.display_email)
          : submit(confirmation.mode, { user_id: confirmation.row.user_id }, confirmation.row.display_email))}>Confirm change</Button></>}>
      <Checkbox label="I understand this takes effect immediately" checked={acknowledged} onCheckedChange={setAcknowledged} disabled={pending} />
    </Dialog>
    <Dialog open={!!access} onOpenChange={open => { if (!open && handedOver) closeAccess(); }} title="Hand over this setup access"
      description={access ? `For ${access.email}. It is shown once, works once and expires in 24 hours. Give it to that person privately; they choose their own password and link their own authenticator.` : ''}
      footer={<Button variant="primary" disabled={!handedOver} onClick={closeAccess}>Done</Button>}>
      {access && <div className="hm-shell-login-form">
        {access.groups && <GroupsOutcome {...access.groups} />}
        <Field label="One-time setup access"><Input type="password" value={access.value} readOnly autoComplete="off" /></Field>
        <Button type="button" onClick={async () => { try { await navigator.clipboard.writeText(access.value); setCopied(true); } catch (_) { setCopied(false); } }}>{copied ? 'Copied' : 'Copy setup access'}</Button>
        <Banner status="warning" title="Trust boundary">Whoever holds this setup access can set a password and sign in as this user, with their current rights and personal spaces.
          There is no email or provider confirmation. Transfer it privately. If it is lost or expires before it is used, issue a new one from this user’s drawer.</Banner>
        <Checkbox label="I have handed it over" checked={handedOver} onCheckedChange={setHandedOver} />
      </div>}
    </Dialog>
  </>;
  return { submit, ask, clear, cancel, creating, setCreating, pending, phase, error, notice, dialogs };
}

// Create a brand-new user with local access. An email that already belongs to a user is refused with an
// actionable message instead of being linked or merged: use "Add local sign-in" on that user. The dialog
// stays open on refusal (a step-up prompt, a conflict) so the person repeats it as typed.
// #3326: `groups` are the active groups this operator may add members to; the new user can join some of them in
// the same step. With none to offer, the dialog is the one without groups.
export function CreateLocalUser({ accounts, disabled, groups = [] }) {
  const formId = useId();
  const [chosen, setChosen] = useState([]);
  const { creating: open, setCreating: setOpen } = accounts;
  const lock = disabled || accounts.pending;
  return <>
    <Button variant="primary" disabled={disabled} onClick={() => { accounts.clear(); setChosen([]); setOpen(true); }}>Create local user</Button>
    <Dialog open={open} onOpenChange={next => { if (!next && !accounts.pending) setOpen(false); }} title="Create local user"
      description={groups.length
        ? 'Creates the user and a one-use setup access for them. It grants only the access of the groups chosen here: grant other access and, if needed, the operator capability separately.'
        : 'Creates the user and a one-use setup access for them. It grants no rights: grant access and, if needed, the operator capability separately.'}
      footer={<><Button disabled={accounts.pending} onClick={() => setOpen(false)}>Cancel</Button>
        <Button type="submit" form={formId} variant="primary" disabled={lock}>{accounts.pending
          ? <><Spinner decorative size="sm" /> {accounts.phase === 'groups' ? 'Adding to groups…' : 'Creating…'}</> : 'Create local user'}</Button></>}>
      <form id={formId} className="hm-identity-dialog-form" onSubmit={event => {
        event.preventDefault();
        const email = String(new FormData(event.currentTarget).get('email') ?? '').trim();
        // Closed before the one-time setup access opens, so two modals never stack.
        if (email) void accounts.submit('create', { email }, email, () => setOpen(false), groups.filter(group => chosen.includes(group.group_id)));
      }}>
        <Field label="Email"><Input name="email" type="email" maxLength={254} required disabled={lock} /></Field>
        {groups.length > 0 && <CheckboxGroup label="Groups" value={chosen} onValueChange={setChosen} disabled={lock}
          description="Optional. The user becomes a member of each group chosen and gets the access it gives from their first sign-in.">
          {groups.map(group => <div key={group.group_id} className="hm-local-group-choice"><Checkbox value={group.group_id} label={group.display_name} /></div>)}
        </CheckboxGroup>}
        {accounts.error && <Banner status="danger" title="Not created" announce>{accounts.error}</Banner>}
      </form>
    </Dialog>
  </>;
}

// Actions for one user, drawn as buttons in the user drawer (#2228; before, items of the row menu). Offered for an active user and for a pending one (imported, or
// created here, who has not finished a first sign-in: #1939); never for a suspended or deleted user. Adding
// local sign-in to one's own account is allowed; an operator changes their own password and authenticator
// under Account security, so reset and disable are not offered on their own row (no self-lockout). Every
// action is confirmed; a setup still valid is only replaced after a confirmation that says so.
export function localActions(row, accounts, disabled, self) {
  if (row.status !== 'active' && row.status !== 'pending') return [];
  const local = row.sign_in?.local;
  const lock = disabled || accounts.pending;
  return [
    ...(!local ? [{ label: 'Add local sign-in', disabled: lock, onClick: () => accounts.ask('add', row) }] : []),
    ...(local === 'setup' ? [{ label: 'Replace setup access…', disabled: lock, onClick: () => accounts.ask('replace', row) }] : []),
    ...(local && local !== 'setup' && !self ? [{ label: local === 'disabled' ? 'Re-enable with new setup…' : 'Reset local access…', disabled: lock, onClick: () => accounts.ask('reset', row) }] : []),
    ...(!self && (local === 'active' || local === 'setup') ? [{ label: 'Disable local sign-in…', danger: true, disabled: lock, onClick: () => accounts.ask('disable', row) }] : []),
  ];
}
