import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertDialog, AlertDialogClose, Badge, Banner, Button, Drawer, DrawerClose, EmptyState, Lozenge, Spinner,
  Tab, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Tabs, TabsList, TabsPanel, ToggleGroup, ToggleGroupItem,
} from '@lesur-ai/hivemind-ui';
import { ConfigHeader, ConfigSection } from './ConfigurationView.jsx';
import { SpacePerson } from './SpacesView.jsx';
import { ActionDialog } from './IdentityAccess.jsx';
import { nameProblem } from './access-components.jsx';
import { useDrawerFocus } from './Tenants.jsx';
import { request, spaceAccessActions, spaceAccessLevels } from './browserAccess.js';
import { spaceAccessLevel } from './space-primitives.jsx';
import { MemoryIncidents, IncidentDetail, spaceIncidents, useOperatorHealth } from './MemoryIncidents.jsx';
import { formatBytes } from './space-base/long/documents-model.js';
import './memory-operations.css';

// Memory Operations (#2195, ACCESS-7): the operator's view of every space of the selected tenant, grouped by project, with
// its operation failures, its direct access and the three operational settings an operator may change without a grant
// (#2196), and the operator's management of projects: create one, open it for its access, attach a space to it (Guillaume,
// 2026-11-10: this screen is the only place where projects are changed; Users & Groups no longer has "Projects and rights").
// It reads only content-free routes: the operator read (#2194: identifiers, closed values, counters, the closed category code
// of the last failure), the access inventory the screen already holds (names), and the instance defaults of space setup.
// Nothing here reads a note, a bank file, a rule or an error text, and nothing links to one: the only way out is the space's
// own page, where the ordinary space rights apply. Writes are the routes "Projects and rights" used (grants, grant_remove,
// projects, space_project_rebind) and the operator settings route (#2196). Design source: the mockup Guillaume validated on
// 2026-11-10 (DESIGN/hivemind/plans/PLAN-2195-memory-operations/); the project drawer, project creation and the attach control
// are derived from the group drawer of Users & Groups.

const PERIODS = [['24h', '24 h', '24 hours'], ['7d', '7 days', '7 days'], ['30d', '30 days', '30 days']];
const KINDS = [['consolidation', 'Consolidation'], ['compaction', 'Compaction'], ['ingestion', 'Ingestion']];
// A read older than this is said to be out of date, with a way to read it again.
const STALE_MS = 5 * 60 * 1000;
const NO_PROJECT = '-';
const levelLabel = level => level === 'manage' ? 'Manage' : spaceAccessLevels.find(item => item.value === level)?.label || 'Unknown';
const levelOptions = spaceAccessLevels.map(item => ({ value: item.value, label: levelLabel(item.value) }));
const kindLabel = kind => ({ user: 'User', group: 'Group', agent: 'Agent' })[kind] || kind;
const plural = (count, word) => `${count} ${count === 1 ? word : `${word}s`}`;

// A threshold in bytes as the mockup writes it: whole kilobytes when it is one, else bytes.
const size = bytes => bytes % 1024 === 0 ? `${bytes / 1024} KB` : `${bytes} bytes`;
const ago = (iso, now) => {
  const minutes = Math.max(0, Math.floor((now - Date.parse(iso)) / 60000));
  return minutes < 60 ? `${Math.max(1, minutes)} min ago` : minutes < 48 * 60 ? `${Math.floor(minutes / 60)} h ago` : `${Math.floor(minutes / 1440)} d ago`;
};
function When({ iso, now }) {
  return iso ? <time dateTime={iso} title={new Date(iso).toLocaleString()}>{ago(iso, now)}</time> : '—';
}

// Sum failures recorded by measured kinds. If none were measured the total is unknown.
function measure(space) {
  const kinds = KINDS.map(([key, label]) => {
    const cell = space.operations?.[key];
    const known = !!cell && Number.isSafeInteger(cell.failed);
    return { key, label, known, cell: known ? cell : null };
  });
  const known = kinds.filter(kind => kind.known);
  const last = known.map(kind => kind.cell.last_failure_at).filter(Boolean).sort().at(-1) || null;
  return {
    kinds, failures: known.length ? known.reduce((sum, kind) => sum + kind.cell.failed, 0) : null, last,
  };
}

function LatestActivity({ space, now, period }) {
  const history = KINDS.flatMap(([key, label]) => {
    const cell = space.operations?.[key];
    return cell?.last_activity_at ? [{ at: cell.last_activity_at, label: label + ' · ' + cell.last_outcome }] : [];
  });
  const index = space.health?.index;
  if (index?.running_since) return <span className="hm-identity-list">Rebuilding<small><When iso={index.running_since} now={now} /></small></span>;
  if (index?.last_at && Date.parse(index.last_at) >= now - ({'24h': 1, '7d': 7, '30d': 30}[period] * 86400000))
    history.push({ at: index.last_at, label: index.last_status === 'ok' ? 'Index rebuilt' : 'Rebuild failed' });
  if (space.health?.running) return 'Maintenance in progress';
  if (space.health?.queued > 0) return plural(space.health.queued, 'queued operation');
  const last = history.sort((a, b) => b.at.localeCompare(a.at))[0];
  return last ? <span className="hm-identity-list">{last.label}<small><When iso={last.at} now={now} /></small></span> : <When iso={measure(space).last} now={now} />;
}

function ActiveIncidentCount({ space }) {
  const count = spaceIncidents(space).length;
  if (space.healthStale) return count ? <Lozenge status="neutral">{count} last known</Lozenge> : '—';
  if (count) return <Lozenge status="warning">{count} active</Lozenge>;
  return space.health?.complete ? 0 : '—';
}

// A person, group or agent as accepted Portal screens show one (#2263): the SpacePerson pattern and the kind as secondary text.
function Recipient({ kind, name }) {
  return <span className="hm-identity-list"><SpacePerson name={name} /><small>{kindLabel(kind)}</small></span>;
}

// A consequential change is confirmed in the design system's AlertDialog (Guillaume, 2026-11-10: "Non, AlertDialog";
// dashboard-reference 2.1): the question as title, the consequence as description, Cancel first, then the verb button.
// It has no close button and no outside-click close: Cancel or Escape cancels. Mounted with its drawer and driven by `open`,
// so it fades in and out, and it keeps what it showed while it fades out. The verb button sends; the dialog closes once the
// request has settled, a refusal included (its message is the drawer's outcome Banner).
function ConfirmDialog({ open, shown, busy, onCancel, onConfirm }) {
  return <AlertDialog open={open} onOpenChange={next => { if (!next && !busy) onCancel(); }} title={shown?.title || 'Confirm change'}
    description={shown?.description || ''}
    footer={<><AlertDialogClose disabled={busy}>Cancel</AlertDialogClose>
      <Button variant={shown?.danger ? 'danger' : 'primary'} disabled={busy || !open} onClick={onConfirm}>
        {busy ? <><Spinner decorative size="sm" /> Sending…</> : shown?.action || 'Confirm change'}</Button></>} />;
}

// Direct access to a space or a project, as the group drawer lists what a group gives (#2263): the recipient, its level as a
// Badge, a Remove… button per row (`data-grant` lets focus find the next target once the row is gone).
function AccessTable({ title, rows, name, disabled, onRemove }) {
  return <div className="hm-identity-table"><Table aria-label={title}><TableHeader><TableRow>
    <TableHead>Recipient</TableHead><TableHead>Access</TableHead><TableHead>Actions</TableHead>
  </TableRow></TableHeader><TableBody>{rows.map(row => {
    const label = name(row.recipient_kind, row.recipient_id);
    const level = spaceAccessLevel(row.actions);
    return <TableRow key={row.grant_id}>
      <TableCell><Recipient kind={row.recipient_kind} name={label} /></TableCell>
      <TableCell>{level ? <Badge color={level === 'manage' ? 'blue' : 'gray'}>{levelLabel(level)}</Badge> : <Lozenge status="neutral" weight="regular">Unknown</Lozenge>}</TableCell>
      <TableCell><Button size="sm" aria-label={`Remove access of ${label}`} data-grant={row.grant_id} disabled={disabled} onClick={() => onRemove(row, label)}>Remove…</Button></TableCell>
    </TableRow>;
  })}</TableBody></Table></div>;
}

// Grant access to a space or a project: one short form, mounted with its drawer and driven by `open`.
function GrantDialog({ open, target, busy, candidates, onClose, onSubmit }) {
  return <ActionDialog open={open} busy={busy} resetOnClose title="Grant access" submit="Grant access"
    onOpenChange={next => { if (!next) onClose(); }}
    description={!target ? '' : target.kind === 'project'
      ? `Give a person, a group or an agent access to project ${target.label}. Every space in the project inherits it.`
      : `Give a person, a group or an agent direct access to ${target.label}. Read, write and manage apply to this space only.`}
    fields={[
      { name: 'kind', label: 'Recipient type', options: [{ value: 'user', label: 'User' }, { value: 'group', label: 'Group' }, { value: 'agent', label: 'Agent' }] },
      { name: 'recipient', label: 'Recipient', options: values => candidates(values.kind) },
      { name: 'level', label: 'Access level', options: levelOptions, default: 'read' },
      { name: 'purpose', label: 'Purpose (recorded in the audit)', maxLength: 512 },
    ]}
    canSubmit={values => !!values.kind && candidates(values.kind).some(row => row.value === values.recipient) && !!values.purpose.trim()}
    onSubmit={onSubmit} />;
}

// `access`: the access inventory of the screen (names and recipients), null until read. `change(route, value, settled)` is the
// access client's own write path (one request at a time, step-up, unconfirmed tracking, refusal reported back). `status` is its
// outcome line. `refreshKey` changes after every settled change, and the operator read is read again.
export function MemoryOperationsPanel({ access, disabled, refreshKey, change, status, onRead }) {
  const [period, setPeriod] = useState('7d');
  const [read, setRead] = useState({ state: 'loading', data: null, failure: '' });
  const [revision, setRevision] = useState(0);
  const directoryRequest = useRef(null);
  const [tablePage, setTablePage] = useState(0);
  const refuseHealth = useCallback(() => {
    directoryRequest.current?.abort();
    setRead({ state: 'refused', data: null, failure: 'Operator access unavailable.' });
  }, []);
  const [openId, setOpenId] = useState(null);
  const [projectId, setProjectId] = useState(null);
  const [tab, setTab] = useState('operations');
  // The dialog open now: `host` is the drawer it opens over ('space', 'project') or the screen ('screen').
  const [dialog, setDialog] = useState(null);
  const [pending, setPending] = useState(false);
  const [defaults, setDefaults] = useState({});
  const [now, setNow] = useState(() => Date.now());
  const shown = useRef({ space: null, project: null, dialog: null });
  const spaceContent = useRef(null);
  const projectContent = useRef(null);
  const focusAfter = useRef(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  // The age of the read is judged against the clock, which moves on its own while the screen stays open.
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 30000); return () => clearInterval(timer); }, []);

  useEffect(() => {
    const controller = new AbortController();
    directoryRequest.current = controller;
    setRead(previous => ({ ...previous, state: previous.data ? 'refreshing' : 'loading' }));
    void (async () => {
      let after = '', inventory = null;
      const cursors = new Set();
      do {
        const params = new URLSearchParams({ window: period, page_after: after });
        const page = await request('operations?' + params, undefined, controller.signal);
        if (controller.signal.aborted) return;
        if (inventory && page.tenant_id !== inventory.tenant_id) { refuseHealth(); return; }
        cursors.add(after);
        const next = page.next_page;
        if (next && cursors.has(next)) throw Error('Invalid space cursor');
        if (inventory) {
          inventory = { ...inventory, projects: [...inventory.projects, ...page.projects], spaces: [...inventory.spaces, ...page.spaces],
            health_scope_complete: inventory.health_scope_complete && page.health_scope_complete,
            operations: inventory.operations.status === page.operations.status ? inventory.operations
              : { ...inventory.operations, status: 'partial' } };
        } else inventory = page;
        setNow(Date.now());
        const received = inventory;
        setRead(prev => next && prev.data?.tenant_id === received.tenant_id && !prev.loadingMore
          ? { ...prev, state: 'refreshing' }
          : { state: 'ready', data: received, loadingMore: !!next, failure: '' });
        after = next;
      } while (after);
      onRead?.(refreshKey, true);
    })().catch(failure => {
      if (controller.signal.aborted) return;
      onRead?.(refreshKey, false);
      // A refusal is the session's (not an operator now, or signed out); anything else leaves the last answer in place.
      setRead(previous => ({ state: failure.refused ? 'refused' : 'unavailable', data: failure.refused ? null : previous.data, failure: failure.message }));
    });
    return () => controller.abort();
  }, [period, revision, refreshKey]);

  const data = read.data;
  const [health, refreshHealth, rescan] = useOperatorHealth(data?.tenant_id, refreshKey + '/' + revision, refuseHealth);
  const spaces = (data?.spaces || []).map(row => {
    const sample = health?.samples.get(row.space_id);
    if (!sample || sample.created_at !== row.created_at) return row;
    return { ...row, health: sample.health, healthStale: now - sample.at > STALE_MS };
  });
  const checked = spaces.filter(s => s.health).length;
  const progress = health?.error ? 'Space health could not be fully refreshed.' :
    read.loadingMore || !health?.done ? (read.loadingMore ? `Checking spaces · ${checked} checked` :
      `Checking spaces · ${checked} of ${spaces.length} checked`) : '';

  const projects = [...(data?.projects || [])].sort((a, b) => a.name.localeCompare(b.name) || a.project_id.localeCompare(b.project_id));
  const projectName = id => projects.find(row => row.project_id === id)?.name || 'Unknown project';
  const openSpace = spaces.find(row => row.space_id === openId);
  if (openSpace) shown.current.space = openSpace;
  const space = openSpace ?? shown.current.space;
  const openProject = projects.find(row => row.project_id === projectId);
  if (openProject) shown.current.project = { row: openProject, spaces: spaces.filter(row => row.project_id === openProject.project_id) };
  const project = openProject ?? shown.current.project?.row;
  const projectSpaces = shown.current.project?.spaces ?? [];
  if (dialog) shown.current.dialog = dialog;
  const dialogShown = dialog ?? shown.current.dialog;
  const drawerOpen = !!openSpace;
  const projectOpen = !!openProject;
  const personal = space?.kind === 'personal';
  const label = PERIODS.find(([value]) => value === period)[2];
  const outcome = data?.operations || {};
  const locked = disabled || pending;
  const listed = read.state === 'ready' || read.state === 'refreshing' || (read.state === 'unavailable' && !!data);

  // A space the refreshed read no longer lists (retired meanwhile) takes its row with it, so its drawer closes and focus goes
  // on purpose to the list, which stays (dashboard-reference 3.2), instead of falling to the page.
  const list = useRef(null);
  const spaceGone = read.state === 'ready' && !!openId && !openSpace;
  useEffect(() => {
    if (!spaceGone) return;
    setOpenId(null); setDialog(null); focusAfter.current = null;
    list.current?.focus();
  }, [spaceGone]);

  // Instance defaults (MID threshold, consolidation threshold, archive policy) come from the operator's space setup read;
  // without them the settings still say "instance default", only without a number. #3721: the same read carries the
  // space's automatic consolidation state, read as the space page reads it, so it is read again at each opening.
  useEffect(() => {
    if (!openSpace || openSpace.kind === 'personal') return undefined;
    const controller = new AbortController(), id = openSpace.space_id;
    setDefaults(old => old[id] ? { ...old, [id]: { ...old[id], automatic_consolidation: undefined } } : old);
    void request(`space-setup?${new URLSearchParams({ space: id })}`, undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setDefaults(old => ({ ...old, [id]: result })); })
      .catch(() => {
        if (controller.signal.aborted) return;
        setDefaults(old => ({ ...old, [id]: { ...old[id], automatic_consolidation: { state: 'unavailable' } } }));
      });
    return () => controller.abort();
  }, [openSpace?.space_id, openSpace?.kind]);

  // Names come from the access inventory; a recipient it does not list is still shown, by the end of its ID.
  const recipientName = (kind, id) => {
    const rows = kind === 'user' ? access?.users : kind === 'group' ? access?.groups : access?.agents;
    const row = rows?.find(item => (item.user_id || item.group_id || item.agent_id) === id);
    return row?.display_name || row?.display_email || `${kindLabel(kind)} …${String(id).slice(-8)}`;
  };

  // After an action completed from a drawer, focus goes on purpose to a visible target inside it (dashboard-reference 3.2):
  // `target` names it (the control that opened the action, else the tab of its panel), else Close. An action whose control
  // goes away (Remove…, Stop…, a button whose label changes) names that control in `gone`: the dialog's own return of focus
  // then finds it removed and leaves focus on a neighbour or on the page, so focus moves once it is gone, wherever it fell.
  // Otherwise focus moves only once it has left the drawer's content. Any key or pointer press of the person ends it.
  const contentOf = host => host === 'project' ? projectContent : spaceContent;
  const popup = host => contentOf(host).current?.closest('[data-slot="drawer-popup"]') ?? null;
  const byText = (host, selector, text) => [...popup(host)?.querySelectorAll(selector) ?? []].find(element => element.textContent === text) ?? null;
  const placeFocus = host => inside => {
    const after = focusAfter.current;
    if (!after || after.host !== host || (after.gone ? !!after.gone() : inside)) return null;
    const target = after.target() ?? byText(host, '[data-slot="drawer-footer"] button', 'Close');
    if (!target?.isConnected || target.disabled) return null;
    // Kept, as "only once focus has left the drawer's content", until the person acts: the dialog's own return of focus
    // can still run after this move.
    focusAfter.current = { host, target: () => target };
    return target;
  };
  useDrawerFocus(drawerOpen, spaceContent, placeFocus('space'));
  useDrawerFocus(projectOpen, projectContent, placeFocus('project'));
  useEffect(() => {
    const cancel = () => { focusAfter.current = null; };
    document.addEventListener('keydown', cancel, true); document.addEventListener('pointerdown', cancel, true);
    return () => { document.removeEventListener('keydown', cancel, true); document.removeEventListener('pointerdown', cancel, true); };
  }, []);

  function openRow(row) { setTab('operations'); setDialog(null); focusAfter.current = null; setOpenId(row.space_id); }
  function openProjectRow(row) { setDialog(null); focusAfter.current = null; setProjectId(row.project_id); }
  function closeDrawer() { setOpenId(null); setDialog(null); focusAfter.current = null; }
  function closeProject() { setProjectId(null); setDialog(null); focusAfter.current = null; }
  // Every request is built from what the dialog showed when it opened (review R1-F1): the space's incarnation, binding,
  // setting values and automatic consolidation override, or the project. A refresh that follows (after any change, or a conflict) never
  // changes what an open dialog sends. A refused confirmation closes, so it is never sent again as it was: acting on the
  // current state means opening the action again, which takes a new snapshot.
  const snapshot = row => !row ? {} : { space_id: row.space_id, created_at: row.created_at, binding_id: row.binding_id ?? null,
    project_id: row.project_id ?? null, threshold: row.settings?.mid_file_threshold_bytes ?? null,
    archive: row.settings?.mid_archive_enabled ?? null, override: row.settings?.automatic_consolidation?.override ?? null };
  function openDialog(next) {
    setDialog(next.snap || next.host !== 'space' ? { project: project?.project_id, ...next } : { ...next, snap: snapshot(space) });
  }

  // A confirmation's change is one access action. Every outcome closes it, and the access client reports it (confirmed,
  // unconfirmed, refused or failed) in the drawer as its outcome Banner. Focus is then placed: after a refusal, nothing
  // changed, so on the control that opened the confirmation (`back`); otherwise as `focus`: { host, target, gone } above.
  function send(route, value, focus, back) {
    return new Promise(resolve => {
      setPending(true);
      void change(route, value, result => {
        if (!alive.current) return;
        focusAfter.current = result.refused ? { host: focus.host, target: back } : focus;
        setDialog(null);
      }).finally(() => { if (alive.current) setPending(false); resolve(); });
    });
  }
  // A form dialog (ActionDialog) reports its own refusal; on any other outcome it closes and focus is placed.
  const submit = (route, value, settled, focus) => change(route, value, result => {
    if (!result.refused) { focusAfter.current = focus; setDialog(null); }
    settled(result);
  });
  const settings = (snap, changes, expected, focus, back) => send('space-settings', {
    space_id: snap.space_id, space_created_at: snap.created_at, expected, changes }, focus, back);

  const holdersOf = rows => new Set((rows || []).map(row => `${row.recipient_kind}:${row.recipient_id}`));
  const candidatesFor = rows => kind => ((kind === 'user' ? access?.users : kind === 'group' ? access?.groups : kind === 'agent' ? access?.agents : null) || [])
    .filter(row => row.status === 'active')
    .map(row => ({ value: row.user_id || row.group_id || row.agent_id, label: row.display_name || row.display_email || row.user_id || row.group_id || row.agent_id }))
    .filter(row => !holdersOf(rows).has(`${kind}:${row.value}`));
  // The two confirmations whose preconditions the server checks only when the request names them (#2301, #2347). Both are
  // built from what the dialog showed when it opened, never from a later refresh. A project change names the incarnation
  // of the space it opened on: a space retired and recreated under the same ID is not attached. A removal names the grant
  // as shown (recipient, resource, actions): the store reuses a grant's ID when it is revoked and regranted, so without
  // them a confirmation left open could revoke a grant regranted since at another level. A grant regranted identically
  // stays indistinguishable (no stored grant generation; out of #2347's scope).
  const rebindRequest = (snap, next) => ({ tag: 'space_project_rebind', space_id: snap.space_id,
    expected_binding_id: snap.binding_id, new_project_id: next, space_incarnation: snap.created_at });
  const removalRequest = grant => ({ tag: 'grant_remove', grant_kind: 'resource', grant_id: grant.grant_id,
    expected: { recipient_kind: grant.recipient_kind, recipient_id: grant.recipient_id,
      resource_kind: grant.resource_kind, resource_id: grant.resource_id, actions: grant.actions } });
  const removeDialog = host => (row, name) => openDialog({ host, kind: 'remove', danger: true, row,
    grant: { grant_id: row.grant_id, recipient_kind: row.recipient_kind, recipient_id: row.recipient_id,
      resource_kind: host === 'project' ? 'project' : 'space', resource_id: host === 'project' ? project.project_id : space.space_id,
      actions: [...row.actions] },
    title: 'Remove this access?', action: 'Remove access',
    description: host === 'project'
      ? `${name} loses the access project ${project.name} gives, in every space of it. New access from this grant is denied first; already admitted work must drain; data remains retained.`
      : `${name} loses direct access to ${space.space_id}. New access from this grant is denied first; already admitted work must drain; data remains retained. Access through the space's project is unchanged.` });
  const grantButton = host => () => byText(host, '[data-grant-action] button, button[data-grant-action]', 'Grant access…');

  const setup = space && defaults[space.space_id];
  const mid = space?.settings || {};
  const threshold = mid.mid_file_threshold_bytes;
  const thresholdText = threshold !== null && threshold !== undefined ? `${size(threshold)} · this space`
    : Number.isSafeInteger(setup?.mid_file_threshold_bytes) ? `${size(setup.mid_file_threshold_bytes)} · instance default` : 'Instance default';
  const archive = mid.mid_archive_enabled;
  const policy = { eligible: 'On', global_pause: 'Off, paused on this instance', not_allowlisted: 'Off, not on the instance allow list' }[setup?.mid_archive_eligibility];
  const archiveText = archive === false ? 'Off · this space' : `${policy || 'Instance policy'} · instance default`;
  // #3721: the space's override decides, otherwise the instance setting; the state is the producer's last check.
  const automatic = mid.automatic_consolidation;
  const automaticOn = Number.isSafeInteger(automatic?.threshold) && automatic.threshold > 0;
  const automaticSource = automatic?.source === 'space' ? 'this space' : 'instance default';
  // #3721: the state is the opened space's, read with its setup as the space page reads it; a failed read says so.
  // The status is a Lozenge whose label states it, as the screen's other statuses (DS status element).
  const automaticState = automaticOn ? { waiting: ['neutral', 'Waiting'], ready: ['information', 'Ready'],
    running: ['information', 'Running'], blocked: ['warning', 'Needs attention'],
    unavailable: ['neutral', 'State unavailable'] }[setup?.automatic_consolidation?.state] : null;
  const automaticText = !automatic ? 'Unknown' : automaticOn
    ? `On · after ${plural(automatic.threshold, 'note')} · ${automaticSource}` : `Off · ${automaticSource}`;
  const settingButton = text => () => byText('space', '[data-panel="settings"] button', text);
  const selectedTab = () => popup('space')?.querySelector('[role="tab"][aria-selected="true"]') ?? null;
  const attachLabel = space?.project_id ? 'Change project…' : 'Attach to a project…';
  // The attach form offers the projects other than the one the space was in when it opened.
  const attachFrom = (dialog?.kind === 'attach' ? dialog.snap : dialogShown?.kind === 'attach' ? dialogShown.snap : null) ?? snapshot(space);
  const projectChoices = [...projects.filter(row => row.project_id !== attachFrom?.project_id).map(row => ({ value: row.project_id, label: row.name })),
    ...(attachFrom?.project_id ? [{ value: NO_PROJECT, label: 'No project' }] : [])];
  const formSnap = kind => (dialog?.kind === kind ? dialog : dialogShown?.kind === kind ? dialogShown : null)?.snap ?? snapshot(space);

  const stale = read.state === 'ready' && outcome.as_of && now - Date.parse(outcome.as_of) > STALE_MS;
  const header = <ConfigHeader eyebrow="Platform Ops" title="Memory Operations"
    description="Space health, storage and activity across this tenant." />;
  const periods = <ToggleGroup aria-label="Period" disabled={read.state === 'loading'} value={[period]} onValueChange={values => { if (values.length) setPeriod(values[0]); }}>
      {PERIODS.map(([value, text]) => <ToggleGroupItem key={value} value={value}>{text}</ToggleGroupItem>)}
    </ToggleGroup>;
  const operationsNotice = outcome.status === 'unavailable'
    ? <Banner status="information" title="Operation counts unavailable">
      {{ not_started: 'Operation history is not collected on this instance yet.', index_unavailable: 'Operation history could not be read now.',
        index_warming: 'Operation history is still loading.', scope_changed: 'The list of spaces changed while it was counted.' }[outcome.reason]
        || 'Operation history could not be read now.'}</Banner>
    : null;

  // The space list: each project with its spaces, then the spaces in no project, personal spaces included. A project row
  // opens the project's drawer; the "No project" row is a heading only.
  const byProject = new Map(projects.map(project => [project.project_id,
    { key: project.project_id, project, name: project.name, rows: [] }]));
  const unassigned = { key: '', project: null, name: 'No project', rows: [] };
  for (const row of spaces) (byProject.get(row.project_id) || unassigned).rows.push(row);
  const allGroups = [...byProject.values(), ...(unassigned.rows.length ? [unassigned] : [])];
  const pageSize = 64;
  const rowCount = allGroups.reduce((n, group) => n + Math.max(1, group.rows.length), 0);
  const lastPage = Math.max(0, Math.ceil(rowCount / pageSize) - 1);
  const pageNumber = Math.min(tablePage, lastPage);
  let offset = 0;
  const groups = [];
  for (const group of allGroups) {
    const start = pageNumber * pageSize - offset;
    offset += Math.max(1, group.rows.length);
    if (start < Math.max(1, group.rows.length) && start + pageSize > 0)
      groups.push({ ...group, total: group.rows.length, rows: group.rows.slice(Math.max(0, start), start + pageSize) });
  }

  const body = read.state === 'loading' ? <p role="status"><Spinner decorative size="sm" /> Loading memory operations…</p>
    : read.state === 'refused' ? <Banner status="warning" title="Operator access needed">
      Memory Operations is for deployment operators. Your current session does not authorize it; sign in again or contact an operator.</Banner>
    : !data ? <Banner status="danger" title="Memory operations could not be read" actions={<Button size="sm" variant="ghost" onClick={() => setRevision(old => old + 1)}>Retry</Button>}>
      {read.failure || 'The server did not answer.'} Nothing has changed.</Banner>
    : !spaces.length && !projects.length ? <EmptyState headingLevel={3} title="No spaces" description="This tenant has no space or project yet." />
    : <div ref={list} tabIndex={-1} role="group" aria-label="Spaces list" className="hm-identity-table hm-memops-table"><Table aria-label="Spaces by project"><TableHeader><TableRow>
      <TableHead>Space</TableHead><TableHead>Storage</TableHead><TableHead>Vault index</TableHead><TableHead>Recorded failures ({label})</TableHead><TableHead>Active incidents</TableHead><TableHead>Latest activity</TableHead>
    </TableRow></TableHeader><TableBody>{groups.flatMap(group => [
      <TableRow key={`project:${group.key}`} className="hm-memops-group"
        {...(group.project ? { 'aria-label': `${group.name}, open project`, selected: group.key === openProject?.project_id, onActivate: () => openProjectRow(group.project) } : {})}>
        <TableCell colSpan={6}><span className="hm-memops-project">
          <strong>{group.name}</strong><span className="hm-identity-muted">{group.rows.length ? plural(group.total, 'space') : 'No space'}</span>
        </span></TableCell></TableRow>,
      ...group.rows.map(row => <TableRow key={row.space_id} selected={row.space_id === openSpace?.space_id}
        aria-label={`${row.space_id}, open space`} onActivate={() => openRow(row)}>
        <TableCell><span className="hm-memops-space hm-identity-list"><span>{row.space_id}</span>
          {(row.health?.complete === false || row.healthStale) && <small>Health partially verified</small>}
          {row.kind === 'personal' && <small>Personal space of {row.owner?.display_name || 'its owner'}</small>}</span></TableCell>
        <TableCell><span className="hm-identity-list">{Number.isSafeInteger(row.health?.memory_bytes) ? formatBytes(row.health.memory_bytes) : 'Not measured'}
          <small>SHORT + MID</small></span></TableCell>
        <TableCell><span className="hm-identity-list">{row.health?.index?.state === 'not_configured' ? 'No archive' :
          Number.isSafeInteger(row.health?.index?.points_count) ? row.health.index.points_count.toLocaleString() + ' vectors' : 'Not measured'}
          {Number.isSafeInteger(row.health?.index?.archive_bytes) && <small>{formatBytes(row.health.index.archive_bytes)} archived</small>}</span></TableCell>
        <TableCell data-count-label={`Recorded failures (${label})`}>{measure(row).failures ?? '—'}</TableCell>
        <TableCell data-count-label="Active incidents"><ActiveIncidentCount space={row} /></TableCell>
        <TableCell><LatestActivity space={row} now={now} period={period} /></TableCell>
      </TableRow>),
    ])}</TableBody></Table></div>;

  const m = space ? measure(space) : null;
  const confirm = dialogShown && ['remove', 'archive', 'stop', 'rebind'].includes(dialogShown.kind) ? dialogShown : null;
  const confirmHost = host => <ConfirmDialog open={!!dialog && dialog === confirm && dialog.host === host} shown={confirm?.host === host ? confirm : null}
    busy={locked} onCancel={() => setDialog(null)}
    onConfirm={() => {
      if (dialog.kind === 'remove') {
        const removed = () => popup(host)?.querySelector(`[data-grant="${CSS.escape(dialog.grant.grant_id)}"]`) ?? null;
        return send('reductions', removalRequest(dialog.grant),
          { host, target: grantButton(host), gone: removed }, removed);
      }
      const archiveButton = () => popup(host)?.querySelector('[data-panel="settings"] [data-setting="archive"]') ?? null;
      if (dialog.kind === 'archive') return settings(dialog.snap, { mid_archive_enabled: dialog.value }, { mid_archive_enabled: dialog.snap.archive },
        { host, target: archiveButton, gone: settingButton(dialog.value === false ? 'Turn off for this space…' : 'Use instance default…') }, archiveButton);
      const projectButton = () => popup(host)?.querySelector('[data-panel="access"] [data-setting="project"]') ?? null;
      if (dialog.kind === 'rebind') return send('reductions', rebindRequest(dialog.snap, dialog.value),
        { host, target: projectButton,
          ...(dialog.label !== (dialog.value ? 'Change project…' : 'Attach to a project…') ? { gone: () => byText(host, '[data-panel="access"] button', dialog.label) } : {}) },
        projectButton);
      return settings(dialog.snap, { automatic_consolidation: 'stop' }, { automatic_consolidation: { override: dialog.snap.override } },
        { host, target: selectedTab, gone: settingButton('Stop…') }, settingButton('Stop…'));
    }} />;

  return <>
    {header}
    {!drawerOpen && !projectOpen && status}
    {read.state === 'refreshing' && <p role="status"><Spinner decorative size="sm" /> Refreshing memory operations…</p>}
    {read.state === 'unavailable' && data && <Banner status="warning" title="Not refreshed" actions={<Button size="sm" variant="ghost" onClick={() => setRevision(old => old + 1)}>Retry</Button>}>
      {read.failure} The list below is the last one read.</Banner>}
    {stale && <Banner status="warning" title="Counts may be out of date" actions={<Button size="sm" variant="ghost" onClick={() => setRevision(old => old + 1)}>Refresh</Button>}>
      Read at {new Date(outcome.as_of).toLocaleTimeString()}. Refresh to count again.</Banner>}
    {data && <MemoryIncidents key={data.tenant_id} spaces={spaces} openSpace={openRow} refresh={refreshHealth} now={now} formatAge={ago}
      progress={progress} onRetry={health?.error || (health?.done && spaces.some(s => !s.health?.complete || s.healthStale)) ? rescan : null} current={read.state === 'ready' && data.health_scope_complete === true} />}
    {data && operationsNotice}
    <ConfigSection title="Spaces by project" description="Current storage and incidents, with activity over the selected period."
      // Not disabled while a change or a refresh runs (its form is): the dialog returns focus to it when it closes.
      action={<div className="hm-config-actions">{periods}{listed ? <Button variant="primary" onClick={() => openDialog({ host: 'screen', kind: 'create' })}>Create project…</Button> : null}</div>}>{body}
      {lastPage > 0 && <div className="hm-identity-inline" aria-label="Space table pages">
        <Button size="sm" variant="secondary" disabled={!pageNumber} onClick={() => setTablePage(pageNumber - 1)}>Previous</Button>
        <span>Page {pageNumber + 1} of {lastPage + 1}</span>
        <Button size="sm" variant="secondary" disabled={pageNumber === lastPage} onClick={() => setTablePage(pageNumber + 1)}>Next</Button>
      </div>}
    </ConfigSection>
    {/* Project creation, as Projects and rights offered it: an operator-only route (`store_create_resource`), which writes
        the project and no grant: since ACCESS-9 (#2237) its creator gets no access to it or to its spaces. */}
    <ActionDialog open={dialog?.kind === 'create'} busy={locked} resetOnClose title="Create project" submit="Create project"
      onOpenChange={open => { if (!open) setDialog(null); }}
      description="A project groups spaces: access given to a project applies to every space in it. Creating a project gives you no access to it or to its spaces."
      fields={[{ name: 'name', label: 'Project name', maxLength: 128, validate: nameProblem }, { name: 'purpose', label: 'Purpose (recorded in the audit)', maxLength: 512 }]}
      canSubmit={values => !!values.name.trim() && !!values.purpose.trim()}
      onSubmit={(values, settled) => change('projects', { display_name: values.name.trim(), purpose: values.purpose.trim() }, result => {
        if (!result.refused) setDialog(null);
        settled(result);
      })} />

    {/* The drawers stay mounted and are driven by `open`, so the DS transition plays both ways (#2255); each keeps the last
        item it showed while it slides out. Their dialogs are mounted with them and driven by `open` too. */}
    <Drawer open={drawerOpen} title={space?.space_id ?? ''} closeLabel="Close space drawer"
      description={!space ? '' : personal ? `Personal space of ${space.owner?.display_name || 'its owner'}` : space.project_id ? `Project ${projectName(space.project_id)}` : 'No project'}
      onOpenChange={open => { if (!open && !pending) closeDrawer(); }}
      footer={space && <>
        {/* DESIGN_SYSTEM Dialog/Drawer: the safe action first. The space page applies the ordinary space rights. */}
        <DrawerClose disabled={pending}>Close</DrawerClose>
        {!personal && <Button disabled={pending} onClick={() => { closeDrawer(); window.location.hash = `#/spaces/${encodeURIComponent(space.space_id)}`; }}>Open space page</Button>}
      </>}>
      {space && <div ref={spaceContent} className="hm-identity-stack hm-account-agent-drawer hm-memops-drawer">
        {drawerOpen && status}
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList aria-label={`${space.space_id} sections`}>
            <Tab value="operations">Operations</Tab><Tab value="access">Access</Tab><Tab value="settings">Settings</Tab>
          </TabsList>

          <TabsPanel value="operations"><div className="hm-memops-panel" data-panel="operations">
            {space.health?.graph_probe === 'not_applicable' && <p className="hm-identity-muted">Background Graph check does not apply to this space.</p>}
            {space.health?.incidents?.map(i => <div className="hm-identity-list" key={i.kind}><IncidentDetail incident={i} />
              {i.reason && <small>Diagnostic code · {i.reason}</small>}
              <p>{i.reason === 'source_object_mismatch' ? 'Verify the backup and reconcile the retained objects with their catalog. After correcting the source, close this panel and retry the rebuild.' :
                i.kind === 'capture_blocked' ? 'Check the capture worker and its last processing result before retrying the capture.' :
                i.kind === 'rebuilding' ? 'Refresh the index status to verify activation.' :
                i.rebuild ? 'Request a rebuild from Active incidents.' : 'Check maintenance and the archive service before requesting another rebuild.'}</p></div>)}
            <p className="hm-identity-muted">Last {label}. Memory content is never shown here.</p>
            {outcome.status === 'unavailable' && <Banner status="information" title="Operation counts unavailable">The operation history could not be read.</Banner>}
            {/* The operator read keeps the closed category code of each kind's last failure, never a count per category or a text. */}
            <div className="hm-identity-table hm-memops-operations"><Table aria-label="Operations" density="compact"><TableHeader><TableRow>
              <TableHead>Operation</TableHead><TableHead>Failed</TableHead><TableHead>Last failure</TableHead><TableHead>Last failure category</TableHead>
            </TableRow></TableHeader><TableBody>{m.kinds.map(kind => <TableRow key={kind.key}>
              <TableCell>{kind.label}</TableCell>
              <TableCell>{kind.known ? <span className="hm-identity-list"><span>{kind.cell.failed} of {kind.cell.failed + kind.cell.succeeded + kind.cell.partial}</span>
                {kind.cell.partial > 0 && <small>{plural(kind.cell.partial, 'partial result')}</small>}</span>
                : <span title="Not measured">—</span>}</TableCell>
              <TableCell><When iso={kind.cell?.last_failure_at} now={now} /></TableCell>
              <TableCell>{kind.cell?.last_failure_category ? <Badge>{kind.cell.last_failure_category}</Badge> : '—'}</TableCell>
            </TableRow>)}</TableBody></Table></div>
          </div></TabsPanel>

          <TabsPanel value="access"><div className="hm-memops-panel" data-panel="access">
            {personal ? <p className="hm-identity-muted">A personal space belongs to its owner. Access to it cannot be granted, and it cannot be in a project.</p> : <>
              <div className="hm-account-agent-toolbar hm-memops-setting">
                <div><strong>Project</strong><p className="hm-identity-muted">{space.project_id
                  ? `${projectName(space.project_id)} · its access applies to this space` : 'No project'}</p></div>
                <Button size="sm" data-setting="project" disabled={locked || !projectChoices.length}
                  onClick={() => openDialog({ host: 'space', kind: 'attach', label: attachLabel })}>{attachLabel}</Button>
              </div>
              <div className="hm-account-agent-toolbar hm-memops-setting">
                <p className="hm-identity-muted">People, groups and agents with direct access to this space.</p>
                <Button size="sm" data-grant-action disabled={locked || !access} onClick={() => openDialog({ host: 'space', kind: 'grant' })}>Grant access…</Button>
              </div>
              {space.accesses.length ? <AccessTable title="Direct access" rows={space.accesses} name={recipientName} disabled={locked} onRemove={removeDialog('space')} />
                : <EmptyState headingLevel={4} title="No direct access" description="Nobody has direct access to this space. Access can still come from its project." />}
            </>}
          </div></TabsPanel>

          <TabsPanel value="settings"><div className="hm-memops-panel" data-panel="settings">
            {personal ? <p className="hm-identity-muted">An operator cannot change the settings of a personal space.</p> : <>
              <div className="hm-account-agent-toolbar hm-memops-setting">
                <div><strong>MID compaction threshold</strong><p className="hm-identity-muted">{thresholdText}</p></div>
                <Button size="sm" disabled={locked} onClick={() => openDialog({ host: 'space', kind: 'threshold' })}>Change…</Button>
              </div>
              <div className="hm-account-agent-toolbar hm-memops-setting">
                <div><strong>MID to LONG archive</strong><p className="hm-identity-muted">{archiveText}</p></div>
                {archive === false
                  ? <Button size="sm" data-setting="archive" disabled={locked} onClick={() => openDialog({ host: 'space', kind: 'archive', value: null, title: 'Use the instance archive policy?',
                    action: 'Use instance default',
                    description: `${space.space_id} follows the instance's MID to LONG archive policy again: new MID files are archived when the instance archives them.` })}>Use instance default…</Button>
                  : <Button size="sm" data-setting="archive" disabled={locked} onClick={() => openDialog({ host: 'space', kind: 'archive', value: false, danger: true, title: 'Turn off the MID to LONG archive?',
                    action: 'Turn off archive',
                    description: `New MID files of ${space.space_id} are no longer projected to LONG. Captures already retained stay pending and nothing is deleted.` })}>Turn off for this space…</Button>}
              </div>
              <div className="hm-account-agent-toolbar hm-memops-setting">
                <div><strong>Automatic consolidation</strong><p className="hm-identity-muted">{automaticText}
                  {automaticState ? <> <Lozenge status={automaticState[0]} weight="regular">{automaticState[1]}</Lozenge></> : null}</p></div>
                {automaticOn
                  ? <Button size="sm" disabled={locked} onClick={() => openDialog({ host: 'space', kind: 'stop', danger: true, title: 'Stop automatic consolidation?',
                    action: 'Stop automatic consolidation',
                    description: `No new automatic consolidation starts for ${space.space_id}. A run already in progress may need the manual recovery. Only a person who manages the space can turn it on again.` })}>Stop…</Button>
                  : <span className="hm-identity-muted">Only a space manager can turn it on.</span>}
              </div>
            </>}
          </div></TabsPanel>
        </Tabs>
      </div>}

      {/* Grant access, the project and the threshold are short forms (Dialog); Remove, the project change, the archive and
          Stop are confirmed in an AlertDialog. */}
      <GrantDialog open={dialog?.kind === 'grant' && dialog.host === 'space'} busy={locked} candidates={candidatesFor(space?.accesses)}
        target={space && { kind: 'space', label: space.space_id }} onClose={() => setDialog(null)}
        onSubmit={(values, settled) => submit('grants', {
          recipient_kind: values.kind, recipient_id: values.recipient, purpose: values.purpose.trim(),
          resource: { resource_kind: 'space', resource_id: formSnap('grant').space_id, actions: spaceAccessActions(values.level) },
          // Binds the grant to the space the form opened on, for every recipient: a space retired and recreated under the
          // same ID meanwhile refuses it (review round 2; for another user's agent the store admits it since #2294).
          space_incarnation: formSnap('grant').created_at,
        }, settled, { host: 'space', target: grantButton('space') })} />
      {/* Attaching, moving or detaching a space: the project is chosen here, then confirmed, as "Assign space to project" did. */}
      <ActionDialog open={dialog?.kind === 'attach'} busy={locked} resetOnClose title={space?.project_id ? 'Change project' : 'Attach to a project'} submit="Review change"
        onOpenChange={open => { if (!open && dialog?.kind === 'attach') setDialog(null); }}
        description={space ? `${space.space_id} inherits the access given to its project. A personal space cannot be in a project.` : ''}
        fields={[{ name: 'project', label: 'Project', options: projectChoices }]}
        canSubmit={values => projectChoices.some(row => row.value === values.project)}
        onSubmit={(values, settled) => {
          settled({ refused: false });
          const next = values.project === NO_PROJECT ? null : values.project;
          openDialog({ host: 'space', kind: 'rebind', snap: attachFrom, value: next, label: attachLabel, title: 'Change the project of this space?',
            action: next ? (attachFrom.project_id ? 'Move to project' : 'Attach to project') : 'Detach from project',
            description: next ? `${attachFrom.space_id} ${attachFrom.project_id ? `leaves ${projectName(attachFrom.project_id)} and ` : ''}joins ${projectName(next)}: access given to ${projectName(next)} applies to it${attachFrom.project_id ? `, and access given to ${projectName(attachFrom.project_id)} no longer does` : ''}.`
              : `${attachFrom.space_id} leaves ${projectName(attachFrom.project_id)}: access given to that project no longer applies to it. Direct access is unchanged.` });
        }} />
      <ActionDialog open={dialog?.kind === 'threshold'} busy={locked} resetOnClose title="MID compaction threshold" submit="Save threshold"
        onOpenChange={open => { if (!open) setDialog(null); }}
        description={space ? `A MID file of ${space.space_id} larger than this is compacted at its next compaction. Current: ${thresholdText}.` : ''}
        fields={[
          { name: 'mode', label: 'Threshold', default: formSnap('threshold').threshold == null ? 'default' : 'space',
            options: [{ value: 'default', label: 'Instance default' }, { value: 'space', label: 'A value for this space' }] },
          { name: 'kb', label: 'Threshold in KB', type: 'number', min: 1, step: 1, show: values => values.mode === 'space',
            default: formSnap('threshold').threshold ? String(Math.max(1, Math.round(formSnap('threshold').threshold / 1024))) : '' },
        ]}
        canSubmit={values => {
          const next = values.mode === 'default' ? null : /^\d+$/.test(values.kb) && Number(values.kb) >= 1 ? Number(values.kb) * 1024 : undefined;
          return next !== undefined && Number.isSafeInteger(next ?? 0) && next !== formSnap('threshold').threshold;
        }}
        onSubmit={(values, settled) => submit('space-settings', { space_id: formSnap('threshold').space_id, space_created_at: formSnap('threshold').created_at,
          expected: { mid_file_threshold_bytes: formSnap('threshold').threshold },
          changes: { mid_file_threshold_bytes: values.mode === 'default' ? null : Number(values.kb) * 1024 } }, settled,
        { host: 'space', target: settingButton('Change…') })} />
      {confirmHost('space')}
    </Drawer>

    {/* The project drawer, derived from the group drawer of Users & Groups (#2190, #2263): the access the project gives,
        with Grant access… and Remove…, then its spaces. Not drawn by the validated mockup. */}
    <Drawer open={projectOpen} title={project?.name ?? ''} closeLabel="Close project drawer"
      description={project ? `Project · ${projectSpaces.length ? plural(projectSpaces.length, 'space') : 'no space'}` : ''}
      onOpenChange={open => { if (!open && !pending) closeProject(); }}
      footer={project && <DrawerClose disabled={pending}>Close</DrawerClose>}>
      {project && <div ref={projectContent} className="hm-identity-stack hm-account-agent-drawer hm-memops-drawer">
        {projectOpen && status}
        <section className="hm-identity-stack" aria-label="Access given by this project">
          <div className="hm-account-agent-toolbar">
            <h3>Access given by this project</h3>
            <Button size="sm" data-grant-action disabled={locked || !access} onClick={() => openDialog({ host: 'project', kind: 'grant' })}>Grant access…</Button>
          </div>
          <p className="hm-identity-muted">Every space in this project gives this access, within each recipient's own rights.</p>
          {project.accesses.length ? <AccessTable title="Project access" rows={project.accesses} name={recipientName} disabled={locked} onRemove={removeDialog('project')} />
            : <EmptyState headingLevel={4} title="No access given" description="Nobody gets access through this project yet. Grant access to give it to every space in it." />}
        </section>
        <section className="hm-identity-stack" aria-label="Spaces">
          <h3>Spaces</h3>
          {projectSpaces.length ? <div className="hm-identity-table"><Table aria-label="Spaces in this project" density="compact"><TableBody>
            {projectSpaces.map(row => <TableRow key={row.space_id}><TableCell>{row.space_id}</TableCell></TableRow>)}
          </TableBody></Table></div>
            : <EmptyState headingLevel={4} title="No space yet" description="Attach a space from its drawer, under Access." />}
        </section>
      </div>}
      <GrantDialog open={dialog?.kind === 'grant' && dialog.host === 'project'} busy={locked} candidates={candidatesFor(project?.accesses)}
        target={project && { kind: 'project', label: project.name }} onClose={() => setDialog(null)}
        onSubmit={(values, settled) => submit('grants', {
          recipient_kind: values.kind, recipient_id: values.recipient, purpose: values.purpose.trim(),
          resource: { resource_kind: 'project', resource_id: (dialog?.project ?? project.project_id), actions: spaceAccessActions(values.level) },
        }, settled, { host: 'project', target: grantButton('project') })} />
      {confirmHost('project')}
    </Drawer>
  </>;
}
