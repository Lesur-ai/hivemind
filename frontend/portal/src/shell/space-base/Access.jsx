import React, { useEffect, useId, useRef, useState } from 'react';
import {
  AlertDialog, AlertDialogClose, Avatar, Badge, Banner, Button, Card, EmptyState, EyeSlashIcon, Field, Icon, Input, InputGroup, Lozenge, MagnifyingGlassIcon, Radio, RadioGroup, Spinner,
  UserIcon, XIcon,
} from '@lesur-ai/hivemind-ui';
import { ActionDialog, Records, useStagedOpen } from '../access-components.jsx';
import { ManageAccessNotice, SpacePerson } from '../space-primitives.jsx';
import { request, spaceAccessLevels } from '../browserAccess.js';
import { uuid4 } from '../requestId.js';
import './access.css';

const accessRoute = 'space.access-grant';
const levels = spaceAccessLevels.map(option => option.value === 'manage' ? { ...option, label: 'Manage' } : option);
const levelLabel = level => levels.find(option => option.value === level)?.label || 'No access';
const kindLabel = { agent: 'Your agent', user: 'User', group: 'Group' };
// The grants list is grouped by recipient type (Guillaume, 2026-11-28, #3203): the caller's own agents that hold access,
// then the other users (without their agents, as the server lists them), then groups. An empty group is not shown.
const grantGroups = [['agent', 'Your agents'], ['user', 'Users'], ['group', 'Groups']];
const keyOf = row => `${row.kind}:${row.id}`;
// The caller's own level on the space (#2124), as the server states it; only a level the caller may grant counts.
const ownLevel = view => view.levels.includes(view.own_level) ? view.own_level : null;
// "Same as my account" names the caller's own level; lower levels keep their usual labels.
const agentLevels = (view, options) => options.map(option => option.value === ownLevel(view)
  ? { ...option, label: `Same as my account (${option.label})` } : option);
const agentCount = count => `${count} ${count === 1 ? 'agent' : 'agents'}`;
// Why "Add all my agents" stopped at an agent, in the words of the single-grant outcomes.
const stopReason = (failure, name) => failure.stepUp ? `Confirm your identity, then add the remaining agents.`
  : failure.code === 'control_conflict' ? `${name} or its access changed.`
  : failure.rateLimited ? `${failure.message} ${name} was not added.`
  : failure.refused ? `Your current session refused access for ${name}.`
  : `The result for ${name} could not be confirmed.`;
const sameLevelHelp = 'Fixed at this level, and never above your own access.';
// An identifier only tells apart results with the same name and type.
const alikeIn = rows => {
  const counts = new Map(), same = row => `${row.kind}:${row.name.toLocaleLowerCase()}`;
  rows.forEach(row => counts.set(same(row), (counts.get(same(row)) || 0) + 1));
  return row => counts.get(same(row)) > 1;
};

// "Add space access" picks its recipient in one box (#2124). Every part is a DS element (#2312), on the Space setup
// pattern (`SpaceSetup.jsx` `AccessSetup`): a search `Input` in its `Field` and `InputGroup`, then a plain list whose rows
// show the name and its type `Badge` and are chosen with a DS `Button`. Empty, it lists the caller's own agents without a
// direct grant; typing filters them and, for a space manager only, searches the tenant's users and groups through the
// unchanged `access/space` query (two characters at least, 20 matches). Once picked, the box shows the recipient's
// avatar, name and type, and can be cleared; focus stays in the box after a pick and returns to it after Clear.
function RecipientSearch({ spaceId, sessionId, view, selection, onSelect, disabled }) {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState(null);
  const input = useRef(null);
  const id = useId();
  const term = query.trim();
  const search = view.can_share && !selection && term.length >= 2;
  useEffect(() => {
    if (!search) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void request('access/space', { space_id: spaceId, session_id: sessionId, query: term }, controller.signal).then(
        value => { if (!controller.signal.aborted) setResult({ term, ...value }); },
        () => { if (!controller.signal.aborted) setResult({ term, error: true }); },
      );
    }, 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [spaceId, sessionId, term, search]);
  // The box takes focus once the dialog has opened, so the agents show at once. Not `autoFocus`: the dialog would then
  // remember the box instead of "Add access" as the place to return focus on close.
  useEffect(() => {
    const frame = requestAnimationFrame(() => input.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, []);
  const needle = term.toLocaleLowerCase();
  const answered = search && result?.term === term;
  const matches = [
    ...view.agents.filter(row => row.name.toLocaleLowerCase().includes(needle)),
    ...(answered && !result.error ? (result.recipients || [])
      .filter(candidate => !view.rows.some(row => row.direct_level && keyOf(row) === keyOf(candidate))) : []),
  ];
  const alike = alikeIn(matches);
  // The results stay listed while nothing is picked, focused or not: collapsing them on blur would move the footer
  // under a pointer already pressing Cancel or Grant access.
  const listed = !selection && !disabled;
  const nameOf = row => `${row.name}, ${kindLabel[row.kind]}${alike(row) ? `, ${row.id.slice(-8)}` : ''}`;
  // The row's Button leaves with the list, so focus moves to the box, which now shows the recipient and its type.
  const pick = row => { onSelect(row); setQuery(''); input.current?.focus(); };
  const clear = () => { onSelect(null); setQuery(''); input.current?.focus(); };
  const pending = listed && search && !answered;
  const none = listed && !matches.length && (term.length >= 2 || (term && !view.can_share)) && (!search || (answered && !result.error));
  // A search cut at 20 matches says so in the box's own help text (DS Field description, #2315).
  const cut = listed && answered && !result.error && result.has_more;
  return <>
    <Field label="Recipient" required disabled={disabled}
      description={selection ? undefined : cut ? 'First 20 matches. Refine the search.' : view.can_share ? 'Your agents, users or groups.' : 'Your agents.'}>
      <InputGroup start={selection ? <Avatar name={selection.name} size="sm" decorative /> : <Icon icon={MagnifyingGlassIcon} />}
        end={selection && <span className="hm-space-access-picked"><span id={`${id}-type`}><Badge>{kindLabel[selection.kind]}</Badge></span>
          <Button type="button" size="icon-sm" variant="ghost" aria-label="Clear recipient" disabled={disabled} onClick={clear}>
            <Icon icon={XIcon} /></Button></span>}>
        {/* A text box once picked: a search box would add the browser's own clear control beside "Clear recipient". */}
        <Input ref={input} type={selection ? 'text' : 'search'} autoComplete="off" maxLength={100} value={selection ? selection.name : query}
          {...(selection ? { 'aria-describedby': `${id}-type` } : {})}
          onKeyDown={event => { if (event.key === 'Enter') event.preventDefault(); }}
          onChange={event => { if (selection) onSelect(null); setQuery(event.target.value); }} />
      </InputGroup>
    </Field>
    {listed && matches.length > 0 && <ul className="hm-space-access-results" aria-label="Recipients">
      {matches.map(row => <li key={keyOf(row)}>
        <SpacePerson name={row.name} /><Badge>{kindLabel[row.kind]}</Badge>{alike(row) && <small className="hm-space-access-id">{row.id.slice(-8)}</small>}
        <Button type="button" size="sm" aria-label={`Select ${nameOf(row)}`} onClick={() => pick(row)}>Select</Button>
      </li>)}
    </ul>}
    {listed && answered && result.error && <Banner status="warning" title="Search unavailable" announce>Try another search.</Banner>}
    {/* One live region for the search state: the DS Spinner while it runs, the DS EmptyState when nothing matches. */}
    <div role="status" className="hm-space-access-search-state">
      {pending && <span className="hm-space-base-status"><Spinner decorative size="sm" /> Searching…</span>}
      {none && <EmptyState title="No match" description="Try another name." />}
    </div>
  </>;
}

// A recipient as the Add dialog results show it (#2310): the Spaces owner pattern (decorative Avatar and name), then
// its type in a DS Badge, the element the design system documents for a category.
// #3140: a user who never signed in can already hold access and act through its agents. Its status is a DS Lozenge,
// as People shows a pending user (IdentityAccess.jsx statusLabels); an active row shows no status, as before.
function Recipient({ row }) {
  return <span className="hm-space-access-recipient"><SpacePerson name={row.name} /><Badge>{kindLabel[row.kind]}</Badge>
    {row.status === 'pending' && <Lozenge status="warning">Pending · never signed in</Lozenge>}</span>;
}

// Rights as the Account agent drawer shows a privilege: the effective level in a Badge with its label, then where it
// comes from. Removing a direct grant can leave inherited (project or group) access in effect.
function AccessRights({ row }) {
  return <span className="hm-space-access-rights">
    <span><Badge color={row.effective_level === 'manage' ? 'blue' : 'gray'}>{levelLabel(row.effective_level)}</Badge></span>
    <small className="hm-space-access-detail">{row.direct_level ? `Direct grant: ${levelLabel(row.direct_level)}` : 'No direct grant'}</small>
    {row.inherited_level && <small className="hm-space-access-detail">Inherited: {levelLabel(row.inherited_level)}</small>}
  </span>;
}

// The privilege of the three dialogs (#2317, #2319). The DS RadioGroup is for two to about six visible options
// (DESIGN_SYSTEM.md "RadioGroup and Radio"); with a single level there is no choice to make, so the level is stated in
// a Badge under the "Privilege" label, with the help text as metadata, and no one-radio group is rendered.
function PrivilegeChoice({ options, value, onChange, description, disabled }) {
  if (options.length === 1) {
    return <div className="hm-space-access-fixed-field">
      <p className="hm-space-access-fixed">Privilege <Badge>{options[0].label}</Badge></p>
      {description && <small className="hm-space-access-detail">{description}</small>}
    </div>;
  }
  if (!options.length) return null;
  return <RadioGroup label="Privilege" name="role" required disabled={disabled} description={description} value={value} onValueChange={onChange}>
    {options.map(option => <Radio key={option.value} value={option.value} label={option.label} />)}
  </RadioGroup>;
}

function CommonAccess({ spaceId, sessionId, metadataReady }) {
  const alive = useRef(false), inFlight = useRef(false), region = useRef(null), refocus = useRef(false), lastView = useRef(null);
  const refreshButton = useRef(null), restoreRefreshFocus = useRef(false);
  const groupId = useId();
  const [revision, setRevision] = useState(0);
  const [view, setView] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [dialog, setDialog] = useState(null);
  // Each dialog stays mounted and is opened by state, so it fades in and out, and keeps its last target while it closes (#2255).
  const adding = useStagedOpen(dialog?.type === 'grant' ? dialog : null);
  const editing = useStagedOpen(dialog?.type === 'edit' ? dialog : null);
  const removing = useStagedOpen(dialog?.type === 'remove' ? dialog : null);
  const addingAll = useStagedOpen(dialog?.type === 'all' ? dialog : null);
  if (view) lastView.current = view;
  const shownView = view ?? lastView.current;
  const refresh = () => { setLoading(true); setRevision(value => value + 1); };

  function refreshFromButton(event) {
    restoreRefreshFocus.current = document.activeElement === event.currentTarget;
    refresh();
  }

  // Chromium can blur the button when the refresh disables it. Return focus after
  // the read only if the button acquired focus and the user has not moved elsewhere.
  useEffect(() => {
    if (loading || !restoreRefreshFocus.current) return;
    restoreRefreshFocus.current = false;
    if (document.activeElement === document.body) refreshButton.current?.focus({ preventScroll: true });
  }, [loading, revision]);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    void request('access/space', { space_id: spaceId, session_id: sessionId }, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      if (result.space_id !== spaceId || !result.incarnation || !Array.isArray(result.rows)
          || !Array.isArray(result.agents) || !Array.isArray(result.levels)
          || !(result.own_level === null || result.levels.includes(result.own_level))) throw new Error('Space access could not be verified.');
      setView(result);
    }).catch(failure => {
      if (controller.signal.aborted) return;
      setView(null);
      setDialog(null);
      setError(failure.status === 403 ? 'Your current session cannot view access to this space.' : 'Try refreshing access.');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [spaceId, sessionId, revision]);
  // #2321, workaround for the design-system AlertDialog focus defect (pinned 0.30.0, tracked by #2323): a press outside the popup lands on the
  // AlertDialog's full-screen viewport or its backdrop, neither focusable, so the browser moves focus to `body` while the
  // dialog stays open and modal (measured in Storybook as on this screen). While the Remove confirmation is open, the default
  // of such a press is prevented, so the control that had focus keeps it. The press still does not close the dialog; presses
  // inside the popup and on any other layer are untouched; the listener goes when the dialog closes. Remove it once the
  // design system keeps focus inside (#2323).
  useEffect(() => {
    if (!removing.open) return undefined;
    const keepFocus = event => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (target.matches('[data-slot="alert-dialog-backdrop"]')
        || [...target.children].some(child => child.matches('[data-slot="alert-dialog-popup"]'))) event.preventDefault();
    };
    document.addEventListener('mousedown', keepFocus, true);
    return () => document.removeEventListener('mousedown', keepFocus, true);
  }, [removing.open]);
  // A change can remove the row, and with it the menu button a closing dialog would return focus to. Once the dialog
  // has faded out and the refresh settled, focus lands on the card's first action unless it already sits in the card
  // (gate step 3.2).
  useEffect(() => {
    if (loading || busy || !refocus.current) return undefined;
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      if (document.querySelector('[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]') && tries < 30) return;
      clearInterval(timer);
      refocus.current = false;
      const card = region.current, held = document.activeElement;
      if (card && !(held && held !== document.body && held.isConnected && card.contains(held))) {
        card.querySelector('[data-access-focus]:not(:disabled)')?.focus();
      }
    }, 50);
    return () => clearInterval(timer);
  }, [loading, busy]);

  const disabled = busy || loading || !metadataReady;
  const raises = (option, row) => levels.findIndex(level => level.value === option.value) > levels.findIndex(level => level.value === row.direct_level);
  // #3140: a pending user's grant may only be reduced; the server refuses a raise, so none is offered.
  const choices = (row = null) => levels.filter(option => shownView.levels.includes(option.value)
    && option.value !== row?.direct_level
    && (row?.status === 'pending' ? row.can_reduce && !raises(option, row)
      : !row?.direct_level || row.can_reduce || raises(option, row)));
  // "Change space access" (#2319) also shows the current level, checked on opening, so its group always has two options
  // at least; that level is never sent (Save waits for another one). The levels it may send are still `choices(row)`.
  const changeLevels = row => levels.filter(option => option.value === row.direct_level || choices(row).some(choice => choice.value === option.value));
  const changeRole = (values, row) => values.role || row.direct_level;

  // The privilege follows the picked recipient's kind (#2124): an agent of the account defaults to the caller's own
  // level, labelled as such; a user or group to Read. Before a pick, the box lists agents first, so the agent default shows.
  const addKind = values => values.recipient?.kind ?? (shownView.agents.length ? 'agent' : 'user');
  const addLevels = values => addKind(values) === 'agent' ? agentLevels(shownView, choices()) : choices();
  const addRole = values => {
    const options = addLevels(values), has = level => options.some(option => option.value === level);
    const fallback = addKind(values) === 'agent' ? ownLevel(shownView) || 'read' : 'read';
    return has(values.role) ? values.role : has(fallback) ? fallback : options[0]?.value || '';
  };

  function save(row, level) {
    return async (_values, settled) => {
      if (!row || inFlight.current || disabled || !view) {
        settled({ refused: true, message: 'Wait for the current session and access information to refresh.' });
        return;
      }
      inFlight.current = true;
      setBusy(true);
      setNotice(null);
      try {
        const result = await request('access/actions', {
          parent_request_id: uuid4(), route: accessRoute,
          request: { space_id: spaceId, space_incarnation: view.incarnation, session_id: sessionId, recipient_kind: row.kind,
            recipient_id: row.id, expected_revision: row.revision ?? null, previous_level: row.direct_level ?? null, level },
        });
        if (result.status !== 'committed') throw new Error('Unknown grant outcome');
        if (alive.current) {
          refocus.current = true;
          settled({ refused: false });
          setNotice({ status: 'success', text: level ? 'Direct grant saved.' : 'Direct grant removed.' });
          refresh();
        }
      } catch (failure) {
        if (!alive.current) return;
        if (failure.stepUp) {
          settled({ refused: true, message: failure.message });
        } else {
          refocus.current = true;
          settled({ refused: false });
          setNotice({ status: 'warning', text: failure.code === 'control_conflict'
            ? 'The grant or recipient changed. Review current access before trying again.'
            : failure.rateLimited ? failure.message : failure.refused ? 'Your current session refused this change.' : 'The result could not be confirmed. Review current access before trying again.' });
          refresh();
        }
      } finally {
        inFlight.current = false;
        if (alive.current) setBusy(false);
      }
    };
  }

  // "Add all my agents" (#2124): no batch write. One ordinary space.access-grant per agent, in turn, each with its own
  // request ID and observed revision, so each grant is ceiling-checked, audited and replayable on its own. The loop
  // stops at the first refusal, conflict, identity confirmation or unknown outcome, never resends blindly, refreshes,
  // and reports how many grants were confirmed. It is not atomic.
  async function saveAll(agents, level, settled) {
    if (!agents.length || inFlight.current || disabled || !view) {
      settled({ refused: true, message: 'Wait for the current session and access information to refresh.' });
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setNotice(null);
    let added = 0, stop = null;
    try {
      for (const agent of agents) {
        try {
          const result = await request('access/actions', {
            parent_request_id: uuid4(), route: accessRoute,
            request: { space_id: spaceId, space_incarnation: view.incarnation, session_id: sessionId, recipient_kind: 'agent',
              recipient_id: agent.id, expected_revision: agent.revision, previous_level: null, level },
          });
          if (result.status !== 'committed') throw new Error('Unknown grant outcome');
          added += 1;
        } catch (failure) {
          stop = { failure, name: agent.name };
          break;
        }
      }
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
    if (!alive.current) return;
    // Nothing changed yet and the first grant asked for an identity confirmation: the dialog stays open to retry.
    if (stop?.failure.stepUp && !added) { settled({ refused: true, message: stop.failure.message }); return; }
    refocus.current = true;
    settled({ refused: false });
    const count = `${added} of ${agentCount(agents.length)} added.`;
    setNotice(stop ? { status: 'warning', text: `${count} ${stopReason(stop.failure, stop.name)}${stop.failure.stepUp ? '' : ' Review current access before trying again.'}` }
      : { status: 'success', text: count });
    refresh();
  }

  const editRow = editing.shown?.row, removeRow = removing.shown?.row, allAgents = addingAll.shown?.agents || [];
  // "Add all my agents" starts on the caller's own level, as before (#2124).
  const allRole = values => values.role || ownLevel(shownView) || 'read';
  // A row's Actions name carries an identifier only beside another row with the same name and type (#2310).
  const alikeRow = alikeIn(view?.rows || []);
  return <div ref={region}><Card headingLevel={2} title="Space access" description="Manage direct access to this space. Inherited access can remain after a direct grant is removed."
    action={<div className="hm-identity-inline">
      <Button ref={refreshButton} size="sm" variant="secondary" onClick={refreshFromButton} disabled={loading || busy} data-access-focus="">Refresh access</Button>
      {view && view.agents.length > 1 && <Button size="sm" variant="secondary" disabled={disabled}
        onClick={() => setDialog({ type: 'all', agents: view.agents })}>Add all my agents</Button>}
      {view && (view.can_share || view.agents.length > 0) && <Button size="sm" variant="primary" disabled={disabled}
        onClick={() => setDialog({ type: 'grant' })}>Add access</Button>}
    </div>}>
    <div className="hm-identity-stack">
      {/* A write's success is a DS Banner (#2315), announced, not dismissible: the next write replaces it, as before. */}
      {notice?.status === 'success' && <Banner status="success" title={notice.text} announce />}
      {notice?.status === 'warning' && <Banner status="warning" title="Check current access" announce>{notice.text}</Banner>}
      {loading && <div role="status" className="hm-space-base-status"><Spinner decorative /> Loading access…</div>}
      {error && <Banner status="warning" title="Space access unavailable" announce>{error}</Banner>}
      {view && (view.rows.length ? <section className="hm-space-access-groups" aria-label="Space access grants">
        {grantGroups.map(([kind, title]) => {
          const rows = view.rows.filter(row => row.kind === kind);
          return rows.length > 0 && <section key={kind} className="hm-space-access-group" aria-labelledby={`${groupId}-${kind}`}>
            <h3 id={`${groupId}-${kind}`}>{title}</h3>
            <Records title={title} density="compact" rows={rows} empty=""
              label={row => `${row.name} (${kindLabel[row.kind]}${alikeRow(row) ? ` · ${row.id.slice(-8)}` : ''})`} columns={[
                ['Recipient', row => <Recipient row={row} />],
                ['Privilege', row => <AccessRights row={row} />],
              ]} menu={row => {
                if (!row.direct_level || !row.editable) return [];
                return [
                  ...(choices(row).length ? [{ label: 'Change access…', disabled, onClick: () => setDialog({ type: 'edit', row }) }] : []),
                  ...(row.can_reduce ? [{ label: 'Remove grant…', danger: true, disabled, onClick: () => setDialog({ type: 'remove', row }) }] : []),
                ];
              }} />
          </section>;
        })}
      </section> : <EmptyState headingLevel={3} title="No grants in your scope" description="Nothing in your current scope." />)}
    </div>
    {shownView && adding.shown && <React.Fragment key={adding.instance}><ActionDialog open={adding.open} title="Add space access" submit="Grant access" busy={disabled} agentFlow
      description="Choose a recipient and a privilege." onOpenChange={open => { if (!open) setDialog(null); }} fields={[]}
      renderFields={(values, update, lock) => <>
        <RecipientSearch spaceId={spaceId} sessionId={sessionId} view={shownView} selection={values.recipient || null} disabled={lock}
          onSelect={recipient => update({ recipient, role: '' })} />
        <PrivilegeChoice options={addLevels(values)} value={addRole(values)} onChange={role => update({ role })} disabled={lock}
          description={addKind(values) === 'agent' ? sameLevelHelp : undefined} />
        {addKind(values) === 'agent' && addRole(values) === 'manage' && <ManageAccessNotice />}
      </>}
      canSubmit={values => !!values.recipient && shownView.levels.includes(addRole(values))}
      onSubmit={(values, settled) => save(values.recipient, addRole(values))(values, settled)} /></React.Fragment>}
    {shownView && editRow && <React.Fragment key={editing.instance}><ActionDialog open={editing.open} title="Change space access" submit="Save access" busy={disabled} agentFlow
      description={`Change the direct grant for ${editRow.name}. Current grant: ${levelLabel(editRow.direct_level)}.`}
      onOpenChange={open => { if (!open) setDialog(null); }}
      fields={[]}
      renderFields={(values, update, lock) => <>
        <PrivilegeChoice options={changeLevels(editRow)} value={changeRole(values, editRow)} onChange={role => update({ role })} disabled={lock} />
        {/* The Manage notice is about agents: it shows when Manage is the new level for an agent, as in "Add space access". */}
        {editRow.kind === 'agent' && changeRole(values, editRow) === 'manage' && editRow.direct_level !== 'manage' && <ManageAccessNotice />}
      </>}
      canSubmit={values => changeRole(values, editRow) !== editRow.direct_level && choices(editRow).some(option => option.value === values.role)}
      onSubmit={(values, settled) => save(editRow, values.role)(values, settled)} /></React.Fragment>}
    {shownView && addingAll.shown && <React.Fragment key={addingAll.instance}><ActionDialog open={addingAll.open} title="Add all my agents"
      submit={`Add ${agentCount(allAgents.length)}`} busy={disabled} agentFlow onOpenChange={open => { if (!open) setDialog(null); }}
      description="Give the same privilege to every agent of your account without a direct grant. It stops at the first refusal."
      fields={[]}
      renderFields={(values, update, lock) => <>
        <PrivilegeChoice options={agentLevels(shownView, choices())} value={allRole(values)} onChange={role => update({ role })} disabled={lock}
          description={sameLevelHelp} />
        {allRole(values) === 'manage' && <ManageAccessNotice />}
        <ul className="hm-space-access-agents" aria-label="Agents to add">{allAgents.map(agent =>
          <li key={agent.id}><SpacePerson name={agent.name} /></li>)}</ul>
      </>}
      canSubmit={values => allAgents.length > 0 && shownView.levels.includes(allRole(values))}
      onSubmit={(values, settled) => saveAll(allAgents, allRole(values), settled)} /></React.Fragment>}
    {/* Removing a grant is destructive, so it asks in the DS AlertDialog (gate §2.1): the question names the recipient,
        the description its consequence, and the footer holds only its two AlertDialogClose choices (#2317). While the
        removal is in flight, the close requested by those buttons is ignored, so the dialog waits for the outcome. Every
        outcome then closes it and is reported on the card, a declined identity confirmation included (nothing changed). */}
    <AlertDialog open={removing.open} onOpenChange={open => { if (!open && !inFlight.current && !busy) setDialog(null); }}
      title={removeRow ? `Remove the direct grant for ${removeRow.name}?` : 'Remove the direct grant?'}
      description={`Its direct access to this space ends.${removeRow?.inherited_level ? ' Inherited access can remain.' : ''}`}
      footer={<>
        <AlertDialogClose disabled={busy}>Cancel</AlertDialogClose>
        <AlertDialogClose variant="danger" disabled={disabled || !removeRow} onClick={() => void save(removeRow, null)({}, outcome => {
          if (outcome.refused) setNotice({ status: 'warning', text: outcome.message });
          setDialog(null);
        })}>{busy ? <><Spinner decorative size="sm" /> Removing…</> : 'Remove grant'}</AlertDialogClose>
      </>} />
  </Card></div>;
}

function SpaceAccess({ snapshot, session }) {
  if (snapshot.route.tab !== 'access') return null;
  const metadata = snapshot.sections.metadata;
  const { spaceId, sessionGeneration, epoch } = snapshot.identity;
  const stored = metadata.data?.kind;
  const kind = stored === 'personal' || stored === 'common' ? stored : 'unknown';
  return <div className="hm-space-access" data-space-access={kind}>
    {kind === 'common' && session?.auth_mode === 'browser' && session.session_id
      ? <CommonAccess key={`${sessionGeneration}:${epoch}:${spaceId}:${session.session_id}`} spaceId={spaceId} sessionId={session.session_id} metadataReady={metadata.status === 'ready'} />
      : <Card><EmptyState headingLevel={2} icon={<Icon icon={kind === 'personal' ? EyeSlashIcon : UserIcon} />}
        title={kind === 'personal' ? 'This personal space is private'
          : kind === 'common' ? 'Sign in to view space access' : 'Access management is coming'}
        description={kind === 'personal' ? 'Only you and the agents you allow can use it. It is never shared with other users or groups. You will soon be able to publish selected Memory Bank (MID) content to a linked space.'
          : kind === 'common' ? 'Space access is managed in the Portal with a signed-in account.'
          : 'You will soon see and manage here who can use this space.'} /></Card>}
  </div>;
}

export function accessModule({ session }) {
  return { slots: { access: snapshot => <SpaceAccess snapshot={snapshot} session={session()} /> } };
}
