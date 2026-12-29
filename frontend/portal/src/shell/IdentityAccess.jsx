import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  Avatar, Badge, Banner, Button, Checkbox, Collapsible, Combobox, Dialog, Drawer, DrawerClose, DropdownMenu, DropdownMenuItem, EmptyState, Field, Input, Link, Lozenge, Radio, RadioGroup, Select, Spinner,
  Tab, Tabs, TabsList, TabsPanel, Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';
import { ConfigHeader, ConfigSection } from './ConfigurationView.jsx';
import { CopyButton, SpacePerson } from './SpacesView.jsx';
import { ManageAccessNotice } from './SpaceSetup.jsx';
import { spaceAccessLevel } from './space-primitives.jsx';
import { publicSpaceHash } from './space-base/public-route.js';
import { CreateLocalUser, SignInMethods, localActions, useLocalAccounts } from './LocalAccounts.jsx';
import { TenantsPanel, tenantSwitchPending, useTenantChoicesRefresh, useTenantSwitch, useTenantSwitchGuard } from './Tenants.jsx';
import { OAuthClients } from './OAuthClients.jsx';
import { MemoryOperationsPanel } from './MemoryOperations.jsx';
import { ClaudeAutoConnect } from './ClaudeAutoConnect.jsx';
import { announceStepUp, takeAgentContinuation } from './stepUp.js';
import { readAgentSpace, request, spaceAccessActions as actions, spaceAccessLevels } from './browserAccess.js';
import { partialNotice, readAccess, readAgentRights } from './accessInventory.js';
export { request, csrf, writeCsrf, bindSessionCsrf, unbindSessionCsrf } from './browserAccess.js';
import { uuid4 } from './requestId.js';
import { ActionDialog, Records, nameProblem, useStagedOpen } from './access-components.jsx';
export { ActionDialog } from './access-components.jsx';

const roles = ['read', 'write', 'manage'].map(value => ({ value, label: { read: 'Read', write: 'Read and write', manage: 'Manage this resource' }[value] }));
const option = (value, label) => ({ value, label });
const canGrant = (resource, level) => spaceAccessLevels.some(option => option.value === level)
  && actions(level).every(action => resource?.actions?.includes(action));
const grant = (resource_kind, resource_id, level) => ({ resource_kind, resource_id, actions: actions(level) });
const tokenDurations = [
  ...[1, 7, 30, 90, 365].map(days => option(String(days), days === 1 ? '1 day' : `${days} days`)),
  option('custom', 'Custom'),
];
const keyOf = row => row.agent_id || row.user_id || row.group_id || row.project_id || row.service_account_id;
const stamp = value => value ? new Date(value).toLocaleString() : '—';
// The API sends `expires_at_utc: null` for a credential the server never expires (#2744).
const credentialExpiry = row => row.expires_at_utc === null ? 'No expiry' : stamp(row.expires_at_utc);
const agentGrantRoute = 'self.agents.space-grant';
const spacePrivileges = spaceAccessLevels.map(item => item.value === 'manage' ? { ...item, label: 'Manage' } : item);
const privilegeLabel = level => spacePrivileges.find(item => item.value === level)?.label || 'No access';

// #3290: an inventory over the response budget arrives without its derived `effective_rights` lists (the key is
// absent). The screen then says so where it would otherwise read "no access".
const RIGHTS_OMITTED = 'Not shown: this inventory is too large to list rights here.';

function SpaceAccessCounts({ agent }) {
  if (!agent.effective_rights) return <span className="hm-identity-muted">{RIGHTS_OMITTED}</span>;
  const counts = { read: 0, write: 0, manage: 0 };
  for (const right of agent.effective_rights || []) {
    const level = right.resource_kind === 'space' && spaceAccessLevel(right.actions);
    if (level) counts[level] += 1;
  }
  return <span className="hm-identity-inline">{spacePrivileges.map(({ value, label }) => (
    <Badge key={value} color={value === 'manage' ? 'blue' : 'gray'}>{label} {counts[value]}</Badge>
  ))}</span>;
}

function AgentSpaceNotes({ agentId, spaceId, readable }) {
  const [details, setDetails] = useState(null);
  useEffect(() => {
    if (!readable) return;
    const controller = new AbortController();
    void readAgentSpace(spaceId, agentId, 0, controller.signal).then(result => {
      if (!controller.signal.aborted) setDetails(result.status === 'ok' ? result : {});
    }).catch(() => { if (!controller.signal.aborted) setDetails({}); });
    return () => controller.abort();
  }, [agentId, spaceId, readable]);
  const count = details?.matching_total;
  return <span className="hm-identity-list hm-account-agent-space-name">
    <strong>{spaceId}</strong>
    {/* #2810: the server names an owner for a personal space only; a common space has none. */}
    {details ? typeof details.owner === 'string' && details.owner
      ? <span className="hm-identity-inline"><small>Owner</small><SpacePerson name={details.owner} /></span> : null
      : <small>{readable ? 'Loading space details…' : 'Space details unavailable'}</small>}
    {readable && <span className="hm-identity-inline">
      <small>{Number.isSafeInteger(count) && count >= 0 ? `${count} open ${count === 1 ? 'note' : 'notes'}`
        : details ? 'Note count unavailable' : 'Counting open notes…'}</small>
      <Link href={publicSpaceHash(spaceId, { tab: 'memory', tier: 'short', shortAgent: agentId })} aria-label={`Read this agent’s notes in ${spaceId}`}>Read notes</Link>
    </span>}
  </span>;
}

function ManagedAgentSpaces({ agent, view, revision, disabled, send, confirm }) {
  const [page, setPage] = useState(0);
  const [edit, setEdit] = useState(null);
  const editing = useStagedOpen(edit);
  const editRow = editing.shown;
  const pageSize = 6;
  const agentGrants = view.grants.filter(row => row.recipient_kind === 'agent' && row.recipient_id === agent.agent_id && row.status === 'active');
  const direct = new Map(agentGrants.filter(row => row.resource_kind === 'space').map(row => [row.resource_id, spaceAccessLevel(row.actions)]));
  // #3290: a reduced inventory carries no derived rights; this drawer then reads its agent's on demand. Until
  // they arrive, and if that read fails, the spaces known from the agent's own grants stay listed with their actions.
  const [onDemand, setOnDemand] = useState(null);
  const omitted = !agent.effective_rights;
  useEffect(() => {
    setOnDemand(null);
    if (!omitted) return undefined;
    const controller = new AbortController();
    void readAgentRights(agent.agent_id, controller.signal)
      .then(rights => { if (!controller.signal.aborted) setOnDemand(rights); }).catch(() => {});
    return () => controller.abort();
  }, [agent.agent_id, omitted, view]);
  const rights = agent.effective_rights || onDemand;
  const effective = new Map((rights || []).filter(row => row.resource_kind === 'space')
    .map(row => [row.resource_id, spaceAccessLevel(row.actions)]));
  const projects = new Set(agentGrants.filter(row => row.resource_kind === 'project').map(row => row.resource_id));
  const inherited = new Set(view.space_projects.filter(row => projects.has(row.project_id)).map(row => row.space_id));
  const all = view.spaces.map(space => ({ ...space, direct: direct.get(space.space_id), effective: effective.get(space.space_id) }))
    .sort((a, b) => a.space_id.localeCompare(b.space_id));
  const available = all.filter(row => row.incarnation && canGrant(row, 'read') && !row.direct);
  const rows = all.filter(row => row.direct || row.effective || (!rights && inherited.has(row.space_id)));
  const last = Math.max(0, Math.ceil(rows.length / pageSize) - 1);
  const currentPage = Math.min(page, last);
  const choices = (row, omit) => spacePrivileges.filter(item => item.value !== omit && canGrant(row, item.value));
  const payload = (space, level) => ({ agent_id: agent.agent_id, expected_revision: agent.association_revision,
    space_id: space.space_id, space_incarnation: space.incarnation, previous_level: space.direct || null, level });
  const editable = agent.status === 'active';

  return <section className="hm-identity-stack" aria-label="Space access">
    <div className="hm-account-agent-toolbar">
      <h3>Space access</h3>
      {editable && <ActionDialog title="Add space" submit="Grant access" busy={disabled || !available.length} resetOnClose agentFlow
        description="Choose a space and a privilege to grant directly to this agent."
        fields={[
          { name: 'resource', label: 'Space', options: available.map(row => option(row.space_id, row.space_id)) },
          { name: 'role', label: 'Privilege', default: 'read', options: values => choices(available.find(row => row.space_id === values.resource)) },
        ]}
        canSubmit={values => canGrant(available.find(row => row.space_id === values.resource), values.role)}
        onSubmit={send(agentGrantRoute, values => payload(available.find(row => row.space_id === values.resource), values.role))} />}
    </div>
    <p className="hm-identity-muted">The privilege includes project access. Changes here apply to direct space grants.</p>
    <Records title="Agent space access" density="compact" rows={rows.slice(currentPage * pageSize, (currentPage + 1) * pageSize)}
      empty="No space access" label={row => row.space_id} columns={[
        ['Space', row => <AgentSpaceNotes key={`${row.space_id}:${row.incarnation}:${revision}`} agentId={agent.agent_id}
          spaceId={row.space_id} readable={!!(rights ? row.effective : row.direct || inherited.has(row.space_id))} />],
        ['Privilege', row => <span className="hm-identity-list">
          <span><Badge color={row.effective === 'manage' ? 'blue' : 'gray'}>{rights ? privilegeLabel(row.effective) : 'Not shown'}</Badge></span>
          {row.direct && row.direct !== row.effective && <small>Direct grant: {privilegeLabel(row.direct)}</small>}
          {inherited.has(row.space_id) && <small>Project grant</small>}
        </span>],
      ]} menu={row => !editable || !row.incarnation || !row.direct || !canGrant(row, 'read') ? [] : [
        { label: 'Change privilege…', disabled: disabled || !choices(row, row.direct).length, onClick: () => setEdit(row) },
        { label: 'Remove grant…', danger: true, disabled, onClick: () => confirm('Remove space grant',
          `Remove this agent’s direct grant on ${row.space_id}?${inherited.has(row.space_id) ? ' Access from its project grant can remain.' : ''}`,
          agentGrantRoute, payload(row, null)) },
      ]} />
    {last > 0 && <div className="hm-identity-inline" aria-label="Space access pages">
      <Button size="sm" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>Previous</Button>
      <span className="hm-identity-muted">Page {currentPage + 1} of {last + 1}</span>
      <Button size="sm" disabled={currentPage === last} onClick={() => setPage(currentPage + 1)}>Next</Button>
    </div>}
    {editRow && <React.Fragment key={editing.instance}><ActionDialog open={editing.open} title="Change space privilege" submit="Save privilege" busy={disabled} agentFlow
      description={`Change the direct grant on ${editRow.space_id}. Current grant: ${privilegeLabel(editRow.direct)}.`}
      onOpenChange={open => { if (!open) setEdit(null); }}
      fields={[{ name: 'role', label: 'Privilege', options: choices(all.find(row => row.space_id === editRow.space_id), editRow.direct) }]}
      canSubmit={values => choices(all.find(row => row.space_id === editRow.space_id), editRow.direct).some(item => item.value === values.role)}
      onSubmit={send(agentGrantRoute, values => payload(editRow, values.role))} /></React.Fragment>}
  </section>;
}

// Replaces the current history entry, so back does not return to a tab that was never offered.
function Redirect({ to }) {
  useEffect(() => { window.location.replace(to); }, [to]);
  return null;
}

// The outcome of a confirmed change; the group drawer shows it as a success Banner, every other outcome as a warning.
const confirmedChange = 'Change confirmed. Current access has been refreshed.';
// The DS asks the lozenge label to state the status (#2263): the raw lifecycle values of the access read become
// readable words. `committed` is the ledger's provisioning state of a personal space, which is then ready to read.
// A value missing here is still shown, capitalised, rather than hidden.
const statusLabels = { active: 'Active', pending: 'Pending', suspended: 'Suspended', deleted: 'Deleted', disabled: 'Disabled',
  revoking: 'Revoking', revoked: 'Revoked', removed: 'Removed', retired: 'Retired', committed: 'Ready' };
function Status({ value }) {
  const label = statusLabels[value] || (typeof value === 'string' && value ? value[0].toUpperCase() + value.slice(1).replaceAll('_', ' ') : 'Unknown');
  return <Lozenge status={['active', 'committed'].includes(value) ? 'success' : ['revoking', 'pending'].includes(value) ? 'warning' : 'neutral'}>{label}</Lozenge>;
}

// A group member as accepted Portal screens show a person or an agent (#2263): the Spaces owner pattern (decorative
// Avatar and name) unchanged, and the kind as the Identity screens' secondary text.
function GroupMember({ kind, name }) {
  return <span className="hm-identity-list"><SpacePerson name={name} /><small>{kind === 'agent' ? 'Agent' : kind === 'user' ? 'User' : kind}</small></span>;
}

// Access a group gives, or a member holds, as the Account agent drawer shows a privilege (#2263): the resource, then
// its level in a Badge with the level's label. A set of actions that is no level reads Unknown, as on Spaces.
function AccessLevels({ title, rights, resourceName }) {
  return <Records title={title} density="compact" rows={rights} empty={title} columns={[
    ['Resource', row => <span className="hm-identity-list"><strong>{resourceName(row)}</strong>
      <small>{(row.resource_kind || 'space') === 'project' ? 'Project' : 'Space'}</small></span>],
    ['Access', row => {
      const level = spaceAccessLevel(row.actions);
      return level ? <Badge color={level === 'manage' ? 'blue' : 'gray'}>{privilegeLabel(level)}</Badge>
        : <Lozenge status="neutral" weight="regular">Unknown</Lozenge>;
    }],
  ]} />;
}

function AgentIdentifier({ id, label = 'agent ID' }) {
  return <span className="hm-agent-identifier">
    <code className="hm-identity-id" title={id}>{id}</code>
    <CopyButton value={id} label={label} />
  </span>;
}

// The personal space as the store session read reports it (active, retired or none). A retired space is said
// to be retired by an operator, never silently absent; sign-in does not re-create it.
function PersonalState({ state, space }) {
  if (state === 'active') return <div className="hm-account-personal-row">
    <Lozenge status="success">Active</Lozenge>{space ? <><strong>{space}</strong><Link href={`#/spaces/${encodeURIComponent(space)}`}>Open your personal space</Link></> : null}</div>;
  if (state === 'retired') return <Banner status="warning" title="Retired by an operator">
    A deployment operator retired your personal space. Signing in again does not re-create it; ask your operator if you need a personal space.</Banner>;
  return <div className="hm-account-personal-row"><Lozenge status="neutral">Not available yet</Lozenge>
    <span className="hm-shell-muted">Hivemind prepares your personal space after you sign in. Refresh later; if it does not appear, ask your operator.</span></div>;
}

// A right as a level badge, the way the Account agents drawer shows a privilege; actions that are no single level stay as words.
function RightLevel({ actions }) {
  const level = spaceAccessLevel(actions);
  return level ? <Badge color={level === 'manage' ? 'blue' : 'gray'}>{privilegeLabel(level)}</Badge> : actions.join(', ');
}

function Rights({ rows }) {
  if (!rows) return RIGHTS_OMITTED;
  return rows.length ? <span className="hm-identity-list">{rows.map(row => <small key={`${row.resource_kind || 'space'}:${row.resource_id || row.space_id}`}>
    {row.resource_kind || 'space'}: {row.resource_id || row.space_id}: {row.actions.join(', ')}
  </small>)}</span> : 'No effective access';
}

const bulkLevelAvailable = (spaces, level) => spaces.some(space => canGrant(space, level));

function bulkSpaceAccess(sharedSpaces, level) {
  if (!bulkLevelAvailable(sharedSpaces, level)) return null;
  // The shared-space catalog is filtered for Read before it reaches this form.
  return sharedSpaces.map(space => ({ space, level: canGrant(space, level) ? level : 'read' }));
}

function ownedAgentGrants(values, spaces, sharedSpaces, projects) {
  if (values.spaceMode === 'none') return [];
  if (values.spaceMode === 'all') {
    return bulkSpaceAccess(sharedSpaces, values.bulkLevel)
      ?.map(({ space, level }) => grant('space', space.space_id, level)) ?? null;
  }
  const selected = Object.entries(values.spaceLevels || {});
  if (selected.some(([id, level]) => !canGrant(spaces.find(space => space.space_id === id), level))) return null;
  const resources = selected.map(([id, level]) => grant('space', id, level));
  if (values.projectId) {
    if (!canGrant(projects.find(project => project.project_id === values.projectId), values.projectLevel)) return null;
    resources.push(grant('project', values.projectId, values.projectLevel));
  }
  return resources.length ? resources : null;
}

function AgentSpaceAccess({ spaces, sharedSpaces, projects, values, change, disabled }) {
  const { spaceMode, bulkLevel, spaceLevels = {}, projectId, projectLevel } = values;
  const available = spaces.filter(space => !Object.hasOwn(spaceLevels, space.space_id));
  const selectedProject = projects.find(project => project.project_id === projectId);
  const levelOptions = resource => spaceAccessLevels.map(level => ({ ...level, disabled: !canGrant(resource, level.value) }));
  const bulkOptions = spaceAccessLevels.map(level => ({ ...level, disabled: !bulkLevelAvailable(sharedSpaces, level.value) }));
  const bulkAccess = bulkSpaceAccess(sharedSpaces, bulkLevel) ?? [];
  const selectedCount = bulkAccess.filter(({ level }) => level === bulkLevel).length;
  const fallbackCount = bulkAccess.length - selectedCount;
  const bulkLabel = spaceAccessLevels.find(level => level.value === bulkLevel)?.label;
  const spaceCount = count => `${count} ${count === 1 ? 'space' : 'spaces'}`;
  return <>
    <RadioGroup label="Grant space access" value={spaceMode} onValueChange={spaceMode => change({ spaceMode })} disabled={disabled}>
      <Radio value="all" label="Give access to all available spaces" disabled={!sharedSpaces.length}
        description={sharedSpaces.length ? `${spaceCount(sharedSpaces.length)} · Shared spaces only` : 'No shared spaces available to grant.'} />
      <Radio value="choose" label="Choose spaces" disabled={!spaces.length && !projects.length} />
      <Radio value="none" label="No access" />
    </RadioGroup>
    {spaceMode === 'all' && <>
      <Field label="Access level" disabled={disabled}>
        <Select options={bulkOptions} value={bulkLevel} onValueChange={bulkLevel => change({ bulkLevel })} />
      </Field>
      {selectedCount > 0 && bulkLevel === 'manage' && <ManageAccessNotice />}
      {bulkAccess.length > 0 && <Collapsible title="View included spaces" disabled={disabled}>
        <ul className="hm-agent-space-list">{bulkAccess.map(({ space, level }) =>
          <li key={space.space_id}>{space.label} · {level === bulkLevel ? bulkLabel : 'Read'}</li>)}</ul>
      </Collapsible>}
      <small className="hm-identity-muted">Personal and future spaces require a separate grant.</small>
      <strong role="status">{selectedCount ? `${spaceCount(selectedCount)} · ${bulkLabel} access` : 'This access is no longer available.'}
        {fallbackCount > 0 && `, ${spaceCount(fallbackCount)} · Read access`}</strong>
    </>}
    {spaceMode === 'choose' && <>
      <Field label="Add space" disabled={disabled || !available.length}>
        <Combobox value={null} placeholder={available.length ? 'Search spaces…' : 'No more spaces available'}
          options={available.map(space => option(space.space_id, space.label))}
          onValueChange={id => { if (id) change({ spaceLevels: { ...spaceLevels, [id]: 'read' } }); }} />
      </Field>
      {Object.entries(spaceLevels).map(([id, level]) => {
        const space = spaces.find(space => space.space_id === id);
        const label = space?.label ?? id;
        return <div className="hm-agent-space-row" key={id}>
          <Field label={`Access for ${label}`} disabled={disabled || !space}
            error={canGrant(space, level) ? undefined : 'This access is no longer available.'}>
            <Select options={levelOptions(space)} value={level} onValueChange={level => change({ spaceLevels: { ...spaceLevels, [id]: level } })} />
          </Field>
          <Button type="button" size="sm" disabled={disabled} aria-label={`Remove ${label}`} onClick={() => {
            const { [id]: removed, ...remaining } = spaceLevels;
            change({ spaceLevels: remaining });
          }}>Remove</Button>
        </div>;
      })}
      {(projects.length > 0 || projectId) && <Collapsible title="Project access (optional)" disabled={disabled}>
        <div className="hm-identity-stack">
          <Field label="Project" description="A project grant also applies to its linked spaces." disabled={disabled}
            error={projectId && !selectedProject ? 'This project is no longer available.' : undefined}>
            <Select options={[option('', 'No project access'), ...projects.map(project => option(project.project_id, project.display_name))]}
              value={projectId} onValueChange={projectId => change({ projectId, projectLevel: 'read' })} />
          </Field>
          {selectedProject && <Field label="Project access level" disabled={disabled}>
            <Select options={levelOptions(selectedProject)}
              value={projectLevel} onValueChange={projectLevel => change({ projectLevel })} />
          </Field>}
        </div>
      </Collapsible>}
      {(Object.values(spaceLevels).includes('manage') || selectedProject && projectLevel === 'manage') && <ManageAccessNotice />}
      <strong role="status">{spaceCount(Object.keys(spaceLevels).length)} selected{projectId ? ' · 1 project' : ''}</strong>
    </>}
    {spaceMode === 'none' && <p className="hm-identity-muted" role="status">This agent will be created without access to any space.</p>}
  </>;
}

// The user's own drawer content (#2228): profile, sign-in, deployment role and current rights, in the order of
// the validated mock. Every action keeps the request and the availability rule of the former row menu; this
// component only draws them. `edit`, `grant` and `reduce` open the dialogs that stay over the drawer.
function ManagedUser({ row, self, groups, status, disabled, localAccounts, edit, grant, reduce, mergeable, mergedInto }) {
  const deleted = row.status === 'deleted';
  const localButtons = localActions(row, localAccounts, disabled, self);
  const operator = !!row.deployment_grant_id;
  const rights = row.effective_rights || [];
  return <div className="hm-identity-stack hm-account-agent-drawer hm-user-drawer">
    {status}
    <section aria-label="Profile" className="hm-user-drawer-fields">
      <div className="hm-user-drawer-row">
        <div>
          <span className="hm-identity-muted">Name</span>
          {/* The person as the Portal shows one elsewhere (SpacePerson: decorative Avatar and name). Without a name there is no one to draw. */}
          <div className="hm-identity-inline">{row.display_name ? <SpacePerson name={row.display_name} /> : <span className="hm-identity-muted">Not set</span>}<Status value={row.status} /></div>
        </div>
        {!deleted && row.display_name_revision && <Button size="sm" disabled={disabled} onClick={() => edit('display-name')}>Edit name</Button>}
      </div>
      <div className="hm-user-drawer-row">
        <div>
          <span className="hm-identity-muted">Email</span>
          <div>{row.display_email}</div>
        </div>
        {!deleted && row.email_revision && <Button size="sm" disabled={disabled} onClick={() => edit('email')}>Edit email</Button>}
      </div>
      <div className="hm-account-agent-id">
        <span className="hm-identity-muted">User ID</span>
        <AgentIdentifier id={row.user_id} label="user ID" />
      </div>
      {/* #2747: offered on a deleted account too: its address stays reserved, and a wrong merge is corrected the same way. */}
      {mergeable && <div className="hm-user-drawer-row">
        <div>
          <span className="hm-identity-muted">Duplicate account</span>
          <p className="hm-identity-muted">{mergedInto ? `Claude connects this address as ${mergedInto}.` : 'Merging makes this address connect Claude as another account.'}</p>
        </div>
        <Button size="sm" disabled={disabled} onClick={() => edit('merge')}>Merge…</Button>
      </div>}
    </section>

    <section aria-label="Sign-in" className="hm-identity-stack">
      <h3>Sign-in</h3>
      <div className="hm-user-drawer-row">
        <div>
          <span className="hm-identity-muted">Methods</span>
          <div>{deleted ? '—' : <SignInMethods row={row} inline />}</div>
        </div>
        {localButtons.length > 0 && <div className="hm-identity-actions">
          {localButtons.map(item => <Button key={item.label} size="sm" disabled={item.disabled} onClick={item.onClick}>{item.label}</Button>)}
        </div>}
      </div>
      {!deleted && <div className="hm-user-drawer-row">
        <div>
          <span className="hm-identity-muted">Portal sessions</span>
          <p className="hm-identity-muted">Ending sessions keeps stored work and agent credentials.</p>
        </div>
        <Button size="sm" disabled={disabled} onClick={() => reduce('End all sessions',
          `End every Portal session for ${row.display_email}? They will need to sign in again. Stored work and agent credentials are retained.`,
          { tag: 'browser_revoke_all', user_id: row.user_id })}>End all sessions…</Button>
      </div>}
    </section>

    <section aria-label="Deployment role" className="hm-identity-stack">
      <h3>Deployment role</h3>
      <div className="hm-user-drawer-row">
        <div>
          {operator ? <Lozenge status={row.status === 'active' ? 'success' : 'neutral'}>{row.status === 'active' ? 'Deployment operator' : 'Inactive operator grant'}</Lozenge>
            : <Lozenge status="neutral">Not an operator</Lozenge>}
          <p className="hm-identity-muted">Operator rights apply to the whole deployment, across tenants.</p>
        </div>
        {!deleted && (operator
          ? !self && <Button size="sm" disabled={disabled} onClick={() => reduce('Revoke operator access',
            `Remove deployment-wide operator rights from ${row.display_email}? Their resource grants and sign-in are retained.`,
            { tag: 'grant_remove', grant_kind: 'deployment', grant_id: row.deployment_grant_id })}>Revoke operator access…</Button>
          : row.status === 'active' && row.deployment_grant_id === null && <Button size="sm" disabled={disabled} onClick={grant}>Grant operator access…</Button>)}
      </div>
    </section>

    <section aria-label="Groups and current rights" className="hm-identity-stack">
      <h3>Groups and current rights</h3>
      <div>
        <span className="hm-identity-muted">Groups</span>
        <div className="hm-identity-inline">{groups.length ? groups.map(group => <Badge key={group.key}>{group.name}</Badge>) : <span className="hm-identity-muted">No group</span>}</div>
      </div>
      {rights.length ? <div className="hm-identity-table">
        <Table aria-label="Current rights" density="compact"><TableHeader><TableRow>
          <TableHead>Resource</TableHead><TableHead>Rights</TableHead>
        </TableRow></TableHeader><TableBody>
          {rights.map(right => <TableRow key={`${right.resource_kind || 'space'}:${right.resource_id || right.space_id}`}>
            <TableCell>{right.resource_kind || 'space'}: {right.resource_id || right.space_id}</TableCell>
            {/* The level as the Account agents drawer shows it (a Badge with its label); rights that are no level keep their words. */}
            <TableCell><RightLevel actions={right.actions} /></TableCell>
          </TableRow>)}
        </TableBody></Table>
      </div> : row.effective_rights ? <EmptyState headingLevel={4} title="No effective access" />
        : <p className="hm-identity-muted">{RIGHTS_OMITTED}</p>}
      <p className="hm-identity-muted">Rights are changed from a group, a project or a space, not from this drawer.</p>
    </section>
  </div>;
}

// The routed screens of the shell (#1682, #2189) share this client. `scope` 'account' is the signed-in
// person's own screen (`#/account/<tab>`); 'identity' is the operator's Users & Groups (`#/identity/<tab>`);
// 'tenants' is the operator's Tenants screen (`#/operator/tenants`), which has no tabs, and so is 'memory', Memory Operations
// (`#/operator/memory`, #2195). The route decides the
// tab; `summary` and `securityPanel` are the Account-only regions the screen supplies.
// `held`: an Account security step shows a one-time display; nothing may reload the screen meanwhile.
export const SCREEN_TITLES = { account: 'Account', identity: 'Users & Groups', tenants: 'Tenants', memory: 'Memory Operations' };
export function IdentityAccess({ scope, tab, onTab, summary, securityPanel, identity, onExclusiveChange, held, onSignOut, unconfirmed, onUnconfirmedChange, onAccess }) {
  const [view, setView] = useState(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [secret, setSecret] = useState(null);
  const [confirmation, setConfirmation] = useState(null);
  const [userForm, setUserForm] = useState(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [inspected, setInspected] = useState(false);
  const [revision, setRevision] = useState(0);
  // #2347: a refusal of what Memory Operations showed says "The screen was refreshed" only once the reads that refusal
  // started have both succeeded: the access inventory (this component, `revision`) and the operator read (the panel,
  // `refreshKey`). `claim` is { revision, message, access, operations }; a failed or superseded read drops it, so the
  // banner never claims a refresh that did not happen.
  const revisionNow = useRef(revision);
  revisionNow.current = revision;
  const [claim, setClaim] = useState(null);
  const settleClaim = (part, key, ok) => setClaim(current => current?.revision !== key ? current : ok ? { ...current, [part]: true } : null);
  useEffect(() => {
    if (!claim?.access || !claim.operations) return;
    setError(current => current === claim.message ? `${current} The screen was refreshed: open the action again to act on the current state.` : current);
    setClaim(null);
  }, [claim]);
  const [personal, setPersonal] = useState(null);
  const [detail, setDetail] = useState(null);
  const [managedAgentId, setManagedAgentId] = useState(null);
  const [managedGroupId, setManagedGroupId] = useState(null);
  const [managedUserId, setManagedUserId] = useState(null);
  const [editAgent, setEditAgent] = useState(null);
  const [newAgentForToken, setNewAgentForToken] = useState(null);
  const renameAgent = useStagedOpen(editAgent);
  const issuedToken = useStagedOpen(newAgentForToken);
  // What the agent drawer, the group drawer and the confirmation showed last: kept while they slide or fade out (#2255).
  const lastAgent = useRef(null);
  const lastGroup = useRef(null);
  const lastConfirmation = useRef(null);
  const [tenantsBusy, setTenantsBusy] = useState(false);
  const switching = useTenantSwitch().pending;
  const localAccounts = useLocalAccounts(() => setRevision(old => old + 1));
  const alive = useRef(true);
  const inFlight = useRef(false);
  const retry = useRef(null);
  const exposed = useRef(null);
  const lastUser = useRef(null);
  const lastForm = useRef(null);
  useEffect(() => { onExclusiveChange?.(busy || !!secret || localAccounts.pending || tenantsBusy || switching); });
  useEffect(() => () => { onExclusiveChange?.(false); }, [onExclusiveChange]);
  useEffect(() => {
    if (scope === 'account' && tab === 'agents') return;
    if (newAgentForToken) setNewAgentForToken(null);
    if (!managedAgentId) return;
    setManagedAgentId(null); setEditAgent(null); setDetail(null); setConfirmation(null);
  }, [scope, tab, managedAgentId, newAgentForToken]);
  // A deleted agent takes with it the row and the button that opened its drawer, so the drawer's own focus return finds nothing
  // and focus would fall to <body>. Once the drawer has slid out, focus moves on purpose to the selected tab of the screen
  // (the agents list's section), unless it already sits on a control of the screen (#2255, gate step 3.2).
  const agentGone = !!view && !!managedAgentId && tab === 'agents' && !view.agents.some(row => row.agent_id === managedAgentId && row.status !== 'deleted');
  useEffect(() => {
    if (!agentGone) return undefined;
    let tries = 0;
    const timer = setInterval(() => {
      tries += 1;
      if (document.querySelector('[data-slot="drawer-popup"]') && tries < 30) return;
      clearInterval(timer);
      const screen = document.querySelector('.hm-identity-access');
      const held = document.activeElement;
      if (screen && !(held && held !== document.body && screen.contains(held))) screen.querySelector('[role="tab"][aria-selected="true"]')?.focus();
    }, 50);
    return () => clearInterval(timer);
  }, [agentGone]);
  const renameButton = useRef(null);
  const renameForm = useRef(null);
  const trackRenameForm = useCallback(form => {
    renameForm.current = form;
    const trigger = renameButton.current;
    const drawer = trigger?.closest('[data-slot="drawer-popup"]');
    return () => {
      renameForm.current = null;
      // The form unmounts after its fade. Give the dialog's focus return a chance
      // to run first, then recover if its trigger was disabled by the refresh.
      requestAnimationFrame(() => {
        if (form.isConnected || renameForm.current || document.activeElement !== document.body
          || renameButton.current !== trigger || !drawer?.matches('[data-open]') || drawer.closest('[inert], [aria-hidden="true"]')) return;
        const destination = trigger.matches(':disabled, [aria-disabled="true"]') ? drawer : trigger;
        destination.focus({ preventScroll: true });
      });
    };
  }, []);
  // The group drawer belongs to the Groups tab of one screen: leaving either (a route change, Back) closes it
  // with its nested detail and confirmation, as for the agent drawer. A still-unconfirmed request stays tracked.
  useEffect(() => {
    if (!managedGroupId) return;
    setManagedGroupId(null); setDetail(null); setConfirmation(null);
  }, [scope, tab]);
  // The user drawer (#2228) is the Users tab's: leaving it closes the drawer with its dialogs, as for a group.
  // A local-access step already sent keeps its own state, so its one-time setup access still shows.
  useEffect(() => {
    if (!managedUserId) return;
    setManagedUserId(null); setUserForm(null); setDetail(null); setConfirmation(null); localAccounts.cancel();
  }, [scope, tab]);
  // The user drawer is modal: while it is open focus stays inside it. When the control that had focus goes away (Delete user… once
  // the user is deleted, Suspend user… once suspended) the browser, or the dialog's return of focus, would leave it on the page
  // behind or on nothing; it is moved on purpose to the drawer's last footer button (Close). A dialog open over the drawer owns focus.
  useEffect(() => {
    if (!managedUserId) return;
    const popup = () => document.querySelector('[data-slot="drawer-popup"]');
    const overlay = '[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"]';
    const keep = () => {
      const drawer = popup();
      const active = document.activeElement;
      if (!drawer || document.querySelector(overlay) || (active && active !== document.body && (drawer.contains(active) || active.closest(overlay)))) return;
      (drawer.querySelector('[data-slot="drawer-footer"] button:last-of-type') ?? drawer).focus({ preventScroll: true });
    };
    // After the event that moved it, once the dialog's own return of focus has run.
    const later = () => { setTimeout(keep, 0); };
    document.addEventListener('focusin', keep);
    document.addEventListener('focusout', later);
    const interval = setInterval(keep, 250);
    return () => { document.removeEventListener('focusin', keep); document.removeEventListener('focusout', later); clearInterval(interval); };
  }, [!!managedUserId]);
  useEffect(() => {
    alive.current = true;
    function hide() { if (document.visibilityState === 'hidden') { exposed.current = null; setSecret(null); } }
    document.addEventListener('visibilitychange', hide);
    return () => { alive.current = false; retry.current = null; exposed.current = null; document.removeEventListener('visibilitychange', hide); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setPersonal(null);
    void readAccess(controller.signal).then(result => {
      if (!controller.signal.aborted) { setView(result); setLoading(false); onAccess?.(result); settleClaim('access', revision, true); }
    }).catch(failure => { if (!controller.signal.aborted) {
      settleClaim('access', revision, false);
      if (failure.sessionLost) { exposed.current = null; retry.current = null; setSecret(null); setNewAgentForToken(null); setView(null); }
      setLoading(false); setError(failure.message);
    } });
    return () => controller.abort();
  }, [identity.user_id, revision]);
  // #2263: once the refreshed inventory no longer lists the open group (it was deleted), its drawer goes, and so does
  // the row that opened it, so the drawer cannot hand focus back. Focus moves on purpose to the groups list: the row
  // now in the deleted one's place, else the last row, else the list itself (its empty state).
  const groupsList = useRef(null);
  const groupBody = useRef(null);
  const openGroupIndex = useRef(0);
  const groupGone = !!view && !loading && tab === 'groups' && !!managedGroupId && !view.groups.some(row => row.group_id === managedGroupId);
  useEffect(() => {
    if (!groupGone) return undefined;
    const popup = groupBody.current?.closest('[data-slot="drawer-popup"]');
    let frame = 0;
    let leftDrawer = false;
    const trackNavigation = event => {
      if (!popup?.contains(event.target)) leftDrawer = true;
    };
    document.addEventListener('pointerdown', trackNavigation, true);
    document.addEventListener('keydown', trackNavigation, true);
    const observer = new MutationObserver(restoreAfterExit);
    function restoreAfterExit() {
      if (popup?.isConnected) return;
      observer.disconnect();
      // The closing drawer still manages focus through its exit. Let the
      // design system finish that work before focusing the surviving list.
      frame = requestAnimationFrame(() => {
        setManagedGroupId(null); setDetail(null);
        const list = groupsList.current;
        if (leftDrawer || !list || list.closest('[inert], [aria-hidden="true"]')) return;
        const rows = list.querySelectorAll('[data-slot="table-body"] > [data-slot="table-row"]');
        (rows[Math.min(openGroupIndex.current, rows.length - 1)] || list).focus();
      });
    }
    if (popup?.isConnected) observer.observe(document.body, { childList: true, subtree: true });
    else restoreAfterExit();
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      document.removeEventListener('pointerdown', trackNavigation, true);
      document.removeEventListener('keydown', trackNavigation, true);
    };
  }, [groupGone, managedGroupId, scope]);
  // #2263: while the group drawer stays open (it is modal), focus stays in it when the element that had it goes: a
  // removed member's row and Actions button, the Retry button once its request settles. Without this it falls to the
  // page, or to the group's row behind the drawer when a closing dialog hands it back to a removed trigger. It moves
  // to the member row now in the removed one's place, else to the drawer's Close. Nothing is done before focus has
  // first entered the drawer (its own initial focus), nor while a dialog or menu open over it owns focus.
  const memberFocusIndex = useRef(null);
  const groupOpen = !!view && tab === 'groups' && !!managedGroupId && view.groups.some(row => row.group_id === managedGroupId);
  useEffect(() => {
    if (!groupOpen) { memberFocusIndex.current = null; return; }
    const popupOf = () => groupBody.current?.closest('[data-slot="drawer-popup"]');
    let inside = !!popupOf()?.contains(document.activeElement);
    let frame = 0;
    const keep = () => {
      const popup = popupOf();
      if (!popup || !inside || document.querySelector('[data-slot="dialog-popup"], [data-slot="alert-dialog-popup"], [data-slot="menu-popup"]')) return;
      const active = document.activeElement;
      if (active && active !== document.body && popup.contains(active)) return;
      const rows = [...popup.querySelectorAll('table[aria-label="Group members"] [data-slot="table-body"] > [data-slot="table-row"]')];
      const index = memberFocusIndex.current;
      memberFocusIndex.current = null;
      ((index !== null && rows[Math.min(index, rows.length - 1)]) || popup.querySelector('[data-slot="drawer-footer"] button:last-of-type') || popup).focus();
    };
    // Checked on the next frame: after the event that caused the change (moving focus during a key press would hand
    // the rest of that press to the new target) and after the overlays' own return of focus.
    const check = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(keep); };
    const entered = event => { if (popupOf()?.contains(event.target)) inside = true; else check(); };
    // A removed element fires no focus event: any change of the page (a row, a button, a closing dialog) is a cue.
    const observer = new MutationObserver(check);
    observer.observe(document.body, { childList: true, subtree: true });
    document.addEventListener('focusin', entered);
    return () => { cancelAnimationFrame(frame); observer.disconnect(); document.removeEventListener('focusin', entered); };
  }, [groupOpen]);

  // `settled` hears the outcome before any one-time secret opens, so a form dialog closes first and two
  // modals never stack. A refusal is reported back to the form instead of the page.
  async function mutate(route, value, retrySame = false, settled = () => {}, continuation = null) {
    if (inFlight.current || tenantSwitchPending()) return;
    if ((retry.current || unconfirmed) && !retrySame) {
      const blocked = 'A previous result is unconfirmed. Check the current state or retry that same request before starting another.';
      setError(blocked); settled({ refused: true, message: blocked }); return;
    }
    inFlight.current = true; setBusy(true); setError(''); setMessage('');
    try {
      let payload = retry.current;
      if (!payload) {
        payload = continuation || { parent_request_id: uuid4(), route, request: value };
        retry.current = payload;
        onUnconfirmedChange?.(payload.parent_request_id); setInspected(false);
      }
      const result = await request('access/actions', payload, undefined, () => {
        if (!alive.current || continuation) return;
        const resumable = !retrySame && payload.route === 'agents' && identity.step_up?.method === 'oidc'
          && identity.session_id && location.hash === '#/identity/agents';
        const action = ['user_display_name_set', 'user_merge'].includes(payload.request?.tag) ? payload.request.tag : payload.route;
        announceStepUp(action, resumable ? () => {
          if (alive.current && location.hash === '#/identity/agents') {
            void mutate(payload.route, payload.request, false, settled, payload);
          }
        } : undefined);
      });
      if (!alive.current) return;
      retry.current = ['committed', 'completed', 'no-child'].includes(result.status) ? null : payload;
      onUnconfirmedChange?.(retry.current?.parent_request_id || null);
      settled({ refused: false });
      if (payload.route === 'self.agents' && result.status === 'committed' && result.agent_id) {
        setNewAgentForToken({ agent_id: result.agent_id, display_name: result.display_name || payload.request.name });
      }
      if (result.secret) { exposed.current = result.secret; setSecret({ value: result.secret, credentialId: result.credential_id }); }
      if (result.status === 'committed' && result.credential_id && !result.secret) setMessage(`Credential ${result.credential_id} exists, but its one-time secret is unavailable. Verify or revoke it before issuing a replacement.`);
      else if (['committed', 'completed'].includes(result.status)) setMessage(confirmedChange);
      else if (result.status === 'no-child') setMessage('No replacement credential was issued. Current authority no longer permits it.');
      else setMessage('The operation is pending or requires recovery. Access reductions may already apply; completion is not confirmed.');
      setConfirmation(null); setAcknowledged(false); setRevision(old => old + 1);
    } catch (failure) {
      if (alive.current) {
        if (retrySame && (failure.stepUp || failure.rateLimited)) {
          // Confirmation or a rate limit (#3124) blocked this retry, but the original result is still unknown.
          setError(failure.message);
          return;
        }
        // A replay conflict can point to an earlier committed receipt. Keep the request tracked in that case.
        const emailConflict = !retrySame && route === 'reductions' && value?.tag === 'user_email_set'
          && failure.code === 'control_conflict';
        // #2747: a merge is checked and committed in one transaction, so a conflict on its first attempt changed nothing.
        const mergeConflict = !retrySame && route === 'reductions' && value?.tag === 'user_merge'
          && failure.code === 'control_conflict';
        const agentConflict = !retrySame && ['self.agents.rename', 'self.agents.delete', agentGrantRoute].includes(route)
          && failure.code === 'control_conflict';
        // #2196: an operator setting is refused as a conflict when the space changed since it was read (another value,
        // a recreated or Mesh-bound space, a consent already stopped). Nothing was committed: it is a refusal to re-read.
        const settingsConflict = !retrySame && route === 'space-settings' && failure.code === 'control_conflict';
        // #2347: a project change naming the space incarnation, or a removal naming the grant as shown (#2301), is refused
        // as control_authority when that state changed since the confirmation opened. The server does not tell that apart
        // from a lost right, so the message names both; neither committed anything. Not on a retry of an unconfirmed
        // request: its first attempt may have committed. The refresh sentence follows once the refresh succeeded (`claim`).
        const shownStateRefused = !retrySame && route === 'reductions' && failure.code === 'control_authority'
          && ((value?.tag === 'space_project_rebind' && 'space_incarnation' in value) || (value?.tag === 'grant_remove' && 'expected' in value));
        const failureMessage = shownStateRefused
          ? 'This space or access changed since the confirmation opened, or you can no longer change it. Nothing was changed.'
          : emailConflict
          ? 'Email change refused. Choose an unused address, or reopen the form if the account changed.'
          : mergeConflict
          ? 'These accounts cannot be merged as they stand now: one changed, they are already merged, or the account to retire belongs to another tenant. Nothing was changed.'
          : agentConflict ? `${route === agentGrantRoute ? 'The agent or its access' : 'This agent'} changed. Reopen the action using its current details.`
          : settingsConflict ? 'This space changed since it was read, or this setting cannot change on it now. Nothing was changed. The screen was refreshed: open the action again to act on the current value.' : failure.message;
        if (failure.refused || emailConflict || mergeConflict || agentConflict || settingsConflict) {
          // Refusing this attempt is not cancellation of earlier durable work.
          // Refresh the inventory before the user explicitly starts another.
          const parent = retry.current?.parent_request_id;
          retry.current = null; onUnconfirmedChange?.(null);
          // A later bump than this one leaves the claim unmatched: the sentence is then never added (the safe side).
          setClaim(shownStateRefused ? { revision: revisionNow.current + 1, message: failureMessage, access: false, operations: false } : null);
          setRevision(old => old + 1);
          // #3124: a rate limit asks for the same request later, not a corrected one; its own message says so.
          setMessage(parent && !failure.rateLimited ? `Request ${parent} was refused. Check current state before submitting a corrected request. Already admitted work is not cancelled.` : '');
          settled({ refused: true, message: failureMessage });
        } else settled({ refused: false });
        setError(continuation && failure.stepUp ? 'Your confirmation expired before the agent could be created. Open Create agent to try again.' : failureMessage);
      }
    } finally {
      inFlight.current = false;
      if (alive.current) setBusy(false);
    }
  }
  useEffect(() => {
    if (scope !== 'identity' || tab !== 'agents' || loading || !view || busy || held || switching) return;
    const continuation = takeAgentContinuation(identity);
    if (!continuation) return;
    if (!view.operator) { setError('Your current session does not authorize creating this agent.'); return; }
    void mutate(null, null, false, undefined, continuation);
  }, [scope, tab, loading, view, busy, held, switching, identity]);
  function confirm(title, description, route, value) {
    setAcknowledged(false); setConfirmation({ title, description, route, value });
  }
  const reduce = (title, description, value) => confirm(title, description, 'reductions', value);
  const clearSecret = () => { exposed.current = null; setSecret(null); };
  async function readPersonal(tier, cursor = null) {
    if (inFlight.current || tenantSwitchPending()) return;
    inFlight.current = true; setBusy(true); setError(''); setPersonal(null);
    try { const result = await request('personal-space/content', { tier, ...(cursor ? { cursor } : {}) }); if (alive.current) setPersonal({ tier, result }); }
    catch (failure) { if (alive.current) { setPersonal(null); setError(failure.message); } }
    finally { inFlight.current = false; if (alive.current) setBusy(false); }
  }
  const options = rows => rows.map(row => option(keyOf(row), row.display_name || row.display_email || row.purpose || keyOf(row)));
  const resource = values => ({ ...JSON.parse(values.resource), actions: actions(values.role) });
  const uncertainty = unconfirmed && <Banner status="warning" title="Unconfirmed operation">
    <div className="hm-identity-stack" aria-label="Unconfirmed operation">
      <p role="status">Unconfirmed request {unconfirmed}.</p>
      <p>Inspect current state before starting another request. The earlier operation may still complete; abandoning this notice does not cancel it or recover an undelivered secret.</p>
      {!retry.current && <p>The session changed. Its previous request cannot be retried here; contact an operator if its outcome is unclear.</p>}
      <Checkbox label="I understand the earlier operation may still complete" checked={inspected} onCheckedChange={setInspected} />
      <div className="hm-identity-actions">
        {retry.current && <Button variant="primary" disabled={busy || !!secret || loading} onClick={() => void mutate(null, null, true)}>Retry the same unconfirmed request</Button>}
        <Button disabled={busy || !!secret || !inspected} onClick={() => {
          retry.current = null; onUnconfirmedChange?.(null); setInspected(false);
          setMessage('Local tracking abandoned after inspection. Earlier durable work has not been cancelled.');
        }}>I inspected current state; allow another request</Button>
      </div>
    </div>
  </Banner>;
  // R2: a switch reloads on the rotated session, so it takes the same exclusive lock as a mutation (no
  // identity change can start meanwhile) and waits for any operation, secret, unconfirmed result, local
  // account step or Account security display to finish. #2191: the switcher is the sidebar's tenant menu;
  // this screen registers that condition and its in-flight claim with it. R4-1: the lock itself is the
  // session's (Tenants.jsx), so it outlives this screen.
  useTenantSwitchGuard(busy || loading || !!secret || !!unconfirmed || !!held || localAccounts.pending || tenantsBusy, {
    claim: () => { if (inFlight.current) return false; inFlight.current = true; return true; },
    release: () => { inFlight.current = false; },
  });
  // Any refresh of this screen reads the tenant choices again, as its own switcher did.
  useTenantChoicesRefresh(revision);
  const status = <>{uncertainty}{error && <p role="alert" className="hm-shell-error">{error}</p>}{message && <p role="status">{message}</p>}</>;
  const account = scope === 'account';
  const refresh = disabledNow => <Button disabled={disabledNow} onClick={() => { setError(''); setRevision(old => old + 1); }}>Refresh access</Button>;
  const title = SCREEN_TITLES[scope];
  const tenantsScreen = scope === 'tenants';
  const header = <ConfigHeader eyebrow={account ? undefined : 'Platform Ops'} title={title}
    description={account ? 'Profile, access and sign-in settings' : tenantsScreen ? 'Deployment operator session. Tenants and their members.'
      : scope === 'memory' ? 'Operations, access and settings of every space in this tenant. Memory content is never shown here.'
      : 'Deployment operator session. People, agents, groups, identity providers and projects.'}
    actions={refresh(busy || loading || !!secret || (scope === 'identity' && tenantsBusy) || switching)} />;
  // #2195: Memory Operations draws its own header (its period choice sits there) and reads its own operator view; it shares
  // this client's write path, step-up, unconfirmed tracking and outcome line, as Tenants does. The access inventory only
  // names recipients, so the screen does not wait for it. Its outcome line is drawn inside the open drawer, as a DS Banner.
  if (scope === 'memory') return <section className="hm-identity-access" aria-label={title}>
    {view && !view.operator ? <>{header}<Banner status="information" title="Operator access needed">{title} is for deployment operators. Your own account, agents and credentials are under <Link href="#/account">Account</Link>.</Banner></>
      : <MemoryOperationsPanel access={view} disabled={busy || loading || !!secret || switching} refreshKey={revision}
        onRead={(key, ok) => settleClaim('operations', key, ok)}
        change={(route, value, settled) => mutate(route, value, false, settled)}
        status={<>{uncertainty}{error && <Banner status="danger" title="Not changed" announce>{error}</Banner>}{message && <p role="status">{message}</p>}</>} />}
  </section>;
  if (!view) return <section className="hm-identity-access" aria-label={title}>{header}{status}
    {!error && <p role="status"><Spinner decorative size="sm" /> Loading your current access…</p>}
  </section>;
  const operator = view.operator && !account;
  const claudeAdmin = scope === 'identity' && operator && identity.operator_scope === 'deployment_operator'
    && identity.tenant_admin && identity.tenant_id;
  // #2655: OAuth clients and hosted registration of the selected tenant, for its deployment operator.
  const oauthAdmin = scope === 'identity' && operator && identity.operator_scope === 'deployment_operator' && identity.tenant_id;
  const accountAgents = account ? view.agents.filter(row => row.association_kind === 'user'
    && row.associated_principal_id === view.user_id && row.status !== 'deleted') : [];
  const activeAgents = new Map(accountAgents.filter(row => row.status === 'active').map(row => [row.agent_id, row.display_name]));
  const now = Date.now();
  const activeCredentials = activeAgents.size ? view.credentials.filter(row => activeAgents.has(row.principal_id)
    && row.revoked_at_utc === null && (row.expires_at_utc === null || Date.parse(row.expires_at_utc) > now)) : [];
  // The agent and group drawers stay mounted and slide on `open` (the DS transition); `openAgent`/`openGroup` say which is
  // open, `managedAgent`/`managedGroup` and `agentDetail`/`groupDetail` what it shows, kept until it has slid out (it can
  // close because the row is gone, or its nested detail is cleared, before the slide has ended).
  const openAgent = tab === 'agents' ? accountAgents.find(row => row.agent_id === managedAgentId) : undefined;
  if (openAgent) lastAgent.current = { row: openAgent, detail };
  const managedAgent = openAgent ?? lastAgent.current?.row;
  const agentDetail = openAgent ? detail : lastAgent.current?.detail ?? null;
  const managedTokens = managedAgent ? view.credentials.filter(row => row.principal_id === managedAgent.agent_id) : [];
  function closeAgent() {
    setManagedAgentId(null); setEditAgent(null); setDetail(null);
  }
  // A deleted group leaves the access read, so its drawer closes once the refreshed inventory no longer lists it.
  const openGroup = tab === 'groups' ? view.groups.find(row => row.group_id === managedGroupId) : undefined;
  // Its members leave the inventory with it, so they are kept too: a deleted group's drawer slides out with the list it showed.
  if (openGroup) lastGroup.current = { row: openGroup, detail, members: view.memberships.filter(row => row.group_id === openGroup.group_id) };
  const managedGroup = openGroup ?? lastGroup.current?.row;
  const groupDetail = openGroup ? detail : lastGroup.current?.detail ?? null;
  const groupMembers = lastGroup.current?.members ?? [];
  function closeGroup() { setManagedGroupId(null); setDetail(null); }
  // A deleted user stays listed (state deleted), so its drawer stays open; it only offers the merge (#2747).
  const managedUser = !account && operator && tab === 'users' ? view.users.find(row => row.user_id === managedUserId) : undefined;
  function closeUser() { setManagedUserId(null); setUserForm(null); setDetail(null); setConfirmation(null); localAccounts.cancel(); }
  const userBusy = busy || localAccounts.pending;
  // What the user drawer draws: the open user, else the last one, until the drawer has finished sliding out.
  if (managedUser) lastUser.current = managedUser;
  const shownUser = managedUser ?? lastUser.current;
  // Likewise for its edit and grant dialogs, which stay mounted and fade: the row of the form being closed, else the shown user.
  if (userForm) lastForm.current = userForm;
  const mergeTargets = row => view.users.filter(user => user.status === 'active' && ![row.user_id, row.merged_into_user_id].includes(user.user_id));
  const formRow = (userForm ?? lastForm.current)?.row ?? shownUser;
  // Groups the user belongs to now: a membership being removed no longer gives access.
  const userGroups = user => view.memberships.filter(row => row.member_kind === 'user' && row.member_id === user.user_id && row.status === 'active')
    .map(row => ({ key: row.membership_id || row.group_id, name: view.groups.find(group => group.group_id === row.group_id)?.display_name || row.group_id }));
  // #3326: the groups Create local user offers, those this person may add a member to, as the group drawer's Add member.
  const memberGroups = view.groups.filter(group => group.status === 'active' && group.can_manage_members)
    .sort((a, b) => a.display_name.localeCompare(b.display_name));
  // The operator inventory also contains resources the person cannot delegate as an owner.
  const ownResources = rows => account && view.operator ? rows.filter(row => row.actions?.includes('read')) : rows;
  const disabled = busy || loading || !!secret || switching;
  const manage = [...view.spaces, ...view.projects].some(row => row.actions?.includes('manage'));
  const resources = [...ownResources(view.spaces).map(row => option(JSON.stringify({ resource_kind: 'space', resource_id: row.space_id }), row.space_id)),
    ...ownResources(view.projects).map(row => option(JSON.stringify({ resource_kind: 'project', resource_id: row.project_id }), `Project: ${row.display_name}`))];
  function allowed(kind, id) { return (kind === 'space' ? view.spaces.find(row => row.space_id === id) : view.projects.find(row => row.project_id === id))?.actions || []; }
  const own = new Set([`user:${view.user_id}`, ...view.agents.map(row => `agent:${row.agent_id}`)]);
  view.memberships.filter(row => row.status !== 'removed' && own.has(`${row.member_kind}:${row.member_id}`)).forEach(row => own.add(`group:${row.group_id}`));
  // A delegated manager's reduction of a grant under Account (an operator's are in Memory Operations, #2195).
  const canReduceGrant = row => (view.delegated_reductions_available && !own.has(`${row.recipient_kind}:${row.recipient_id}`)
    && (row.recipient_kind !== 'group' || view.groups.find(group => group.group_id === row.recipient_id)?.can_manage_members)
    && ['manage', ...row.actions].every(value => allowed(row.resource_kind, row.resource_id).includes(value)));
  const canReduceMember = row => (operator && (view.delegated_reductions_available || !(row.member_kind === 'user' && row.member_id === view.user_id))) || (view.delegated_reductions_available && !own.has(`${row.member_kind}:${row.member_id}`)
    && view.groups.find(group => group.group_id === row.group_id)?.can_manage_members);
  // An agent's initial access and a resource grant are grants on one named resource, never a credential ceiling.
  const resourceFields = [{ name: 'resource', label: 'Resource', options: resources, required: false },
    { name: 'role', label: 'Access level', options: values => {
      const selected = values.resource ? JSON.parse(values.resource) : null;
      return operator || !selected ? roles.filter(role => operator || role.value === 'read')
        : roles.filter(role => actions(role.value).every(value => allowed(selected.resource_kind, selected.resource_id).includes(value)));
    }, default: 'read' }];
  const personalSpaceIds = new Set(view.personal_spaces.map(row => row.space_id));
  const personalResources = new Set([...personalSpaceIds].map(id => JSON.stringify({ resource_kind: 'space', resource_id: id })));
  const operatorCreationResources = [{ ...resourceFields[0], options: resources.filter(item => !personalResources.has(item.value)) }, resourceFields[1]];
  const grantableSpaces = view.spaces.filter(row => canGrant(row, 'read')).map(row => ({
    ...row, label: personalSpaceIds.has(row.space_id) ? 'Personal space' : row.space_id,
  }));
  const sharedSpaces = grantableSpaces.filter(row => !personalSpaceIds.has(row.space_id));
  const grantableProjects = view.projects.filter(row => canGrant(row, 'read'));
  const accessDefaults = { spaceMode: sharedSpaces.length ? 'all' : 'none', bulkLevel: 'read', projectId: '', projectLevel: 'read' };
  const ownedGrants = values => ownedAgentGrants({ ...accessDefaults, ...values }, grantableSpaces, sharedSpaces, grantableProjects);
  // #1740 cuts credential ceilings and capability flags from the reconciled store contract (a store session
  // view names its tenant). A ledger deployment still scopes a credential by its ceiling: an empty one would
  // deny every resource, so ledger sessions keep that selection until #1731 removes the ledger.
  const ledger = !Object.hasOwn(identity, 'tenant_id');
  const capabilityFlags = !ledger ? [] : operator ? ['ingest', 'personal-maintenance', 'publish'] : view.scopes?.capability_flags || [];
  const ceiling = values => values.resource ? [resource(values)] : [];
  const principals = kind => options((kind === 'user' ? view.users : kind === 'agent' ? view.agents : kind === 'service_account' ? view.service_accounts : view.groups).filter(row => row.status === 'active'));
  const name = (kind, id) => (kind === 'user' ? view.users : kind === 'agent' ? view.agents : kind === 'group' ? view.groups : kind === 'project' ? view.projects : view.service_accounts)
    .find(row => keyOf(row) === id)?.display_name || view.users.find(row => row.user_id === id)?.display_email || id;
  const form = props => <ActionDialog busy={disabled} {...props} />;
  // Forms resolve their dialog through `settled`; every mutation keeps the one in-flight guard above.
  const send = (route, build) => (values, settled) => mutate(route, build(values), false, settled);
  const details = { onDetails: setDetail };
  // A right's resource as the group drawer names it (#2263): a space by its ID, a project by its name.
  const resourceName = row => (row.resource_kind || 'space') === 'project' ? name('project', row.resource_id) : row.resource_id || row.space_id;

  const agentOwner = row => {
    if (row.association_kind === 'none') return 'System Agent';
    if (row.association_kind !== 'user') return name(row.association_kind, row.associated_principal_id);
    const owner = view.users.find(user => user.user_id === row.associated_principal_id);
    if (!owner) return 'User unavailable';

    const displayName = owner.display_name?.trim();
    const profileName = displayName && !/\S+@\S+/.test(displayName) ? displayName : null;
    const label = profileName || (owner.user_id === view.user_id ? 'Your account' : `User …${owner.user_id.slice(-8)}`);
    return <Button size="sm" className="hm-agent-owner" aria-label={`Open owner: ${label}`}
      onClick={() => setDetail(previous => ({ title: label, back: previous,
        items: [['User ID', owner.user_id], ['Status', <Status value={owner.status} />]] }))}>
      <Avatar name={profileName || owner.user_id} size="sm" decorative />
      <span className="hm-agent-owner-name" title={label}>{label}</span>
    </Button>;
  };
  const agentDetails = row => [[row.association_kind === 'none' ? 'Type' : 'Owner', agentOwner(row)],
    ['Agent ID', <AgentIdentifier id={row.agent_id} />]];
  const accountTokenLabel = (row, oauthLabel = 'OAuth connection') => `${row.oauth_managed ? oauthLabel : 'API token'} …${row.credential_id.slice(-8)}`;
  const describedCredential = (row, label) => row.description ? <>{label}<small>{row.description}</small></> : label;
  // A null expiry never expires (#2744); `new Date(null)` is 1970 and would read as Expired.
  const credentialState = (row, issued = 'Issued') => row.revoked_at_utc ? 'Revoked'
    : row.expires_at_utc !== null && Date.parse(row.expires_at_utc) <= Date.now() ? 'Expired' : issued;
  const tokenStatus = { Issued: 'success', Expired: 'warning', Revoked: 'neutral' };
  const credentialIdentityDetails = row => [['Credential ID', row.credential_id],
    ...(row.description ? [['Description', row.description]] : [])];
  const credentialDetails = row => [...credentialIdentityDetails(row), ['Effective rights', !row.effective_rights ? RIGHTS_OMITTED : row.effective_rights.length
    ? <span className="hm-identity-list">{row.effective_rights.map(r => <small key={r.space_id}>{r.space_id}: {r.actions.join(', ')}</small>)}</span> : 'No effective access']];
  const credentialMenu = row => row.oauth_managed && !operator ? 'Manage this OAuth connection in your MCP client'
    : !operator && !view.delegated_reductions_available ? 'Ask an operator to revoke: an independent phase worker is required'
    : row.revoked_at_utc ? [] : [{ label: account ? 'Revoke API token…' : 'Revoke credential…', danger: true, disabled, onClick: () => operator
      ? reduce('Revoke credential', 'Revocation is permanent and denies new requests. Already admitted work must drain before completion is confirmed.', { tag: 'record_revoke', record_kind: 'credential', record_id: row.credential_id })
      : confirm('Revoke API token', 'Revocation is permanent. Data and the agent are retained.', 'self.revocations', { credential_id: row.credential_id }) }];
  const issueCredential = (agent, dialogProps = {}) => form({
    title: agent ? 'Issue API token' : 'Issue credential',
    fields: [
      ...(!agent ? [{ name: 'agent', label: 'Agent', options: options(view.agents.filter(row => row.status === 'active'
        && (row.association_kind === 'none' || row.associated_principal_id === view.user_id))) }] : []),
      ...(!ledger ? [{ name: 'description', label: 'Description', description: 'Optional. Describe where or how this token is used.',
        required: false, maxLength: 256 }] : []),
      ...(ledger ? [{ ...resourceFields[0], label: 'Resource ceiling' }, { ...resourceFields[1], label: 'Access ceiling' },
        ...capabilityFlags.map(flag => ({ name: `flag-${flag}`, label: {
          ingest: 'Allow ingestion', 'personal-maintenance': 'Allow personal maintenance', publish: 'Allow owner-confirmed publication',
        }[flag], checkbox: true }))] : []),
      ...(ledger || operator ? [{ name: 'expires', label: 'Expiry (UTC, optional)', required: false }]
        : [{ name: 'duration', label: 'Duration', options: tokenDurations, default: '1' },
          { name: 'customDays', label: 'Number of days', description: 'Enter a whole number from 1 to 365.',
            type: 'number', min: 1, max: 365, step: 1, show: values => values.duration === 'custom' }]),
    ],
    description: [
      agent && `Issue a token for ${agent.display_name}.`,
      ledger ? 'Use a finite UTC expiry. An empty ceiling grants no access. The backend enforces current grants, association and issuance limits.'
        : operator ? 'Issue a credential for a standalone agent or one linked to you. For an agent linked to someone else, its owner issues the credential.'
          : 'Choose how long this token is valid.',
    ].filter(Boolean).join(' '),
    onSubmit: send(operator ? 'credentials' : 'self.credentials', values => {
      const flags = capabilityFlags.filter(flag => values[`flag-${flag}`]);
      const expiry = ledger || operator ? { [operator ? 'expires_at_utc' : 'expires']: values.expires || null }
        : { expires_in_days: Number(values.duration === 'custom' ? values.customDays : values.duration) };
      const description = values.description?.trim();
      const metadata = description ? { description } : {};
      return operator ? { agent_id: values.agent, resource_ceiling: ledger ? ceiling(values) : [], capability_flags: flags, ...expiry, ...metadata }
        : { agent_id: agent.agent_id, resources: ledger ? ceiling(values) : [], flags, ...expiry, ...metadata };
    }),
    ...dialogProps,
  });

  // Account keeps its self-service agent actions for deployment operators too.
  const showGroups = account && !view.operator && (view.groups.length > 0 || view.memberships.length > 0);
  const showProjects = account && !view.operator && (manage || view.projects.length > 0 || view.grants.length > 0 || view.space_projects.length > 0);
  const tabs = account
    ? [['personal', 'Personal space'], ['agents', 'Agents'], ['security', 'Security'],
      ...(showGroups ? [['groups', 'Groups']] : []), ...(showProjects ? [['projects', 'Projects and rights']] : [])]
    : tenantsScreen ? []
    // #2195: the operator manages projects (creation, access, the spaces in them) in Memory Operations only; Users & Groups
    // no longer has "Projects and rights". A delegated manager keeps that tab under Account.
    : operator ? [['users', 'Users'], ['agents', 'Agents and credentials'], ['groups', 'Groups'], ['providers', 'Identity providers'],
      ...(claudeAdmin ? [['claude-auto-connect', 'Claude Auto-connect']] : []), ...(oauthAdmin ? [['oauth-clients', 'OAuth clients']] : [])] : [];
  const current = tabs.find(([value]) => value === tab)?.[0];

  if (!account && !operator) return <section className="hm-identity-access" aria-label={title}>
    {header}{status}
    <Banner status="information" title="Operator access needed">{title} is for deployment operators. Your own account, agents and credentials are under <Link href="#/account">Account</Link>.</Banner>
  </section>;

  // The drawer that is open hosts the confirmation and the one-time token dialog (a modal drawer makes whatever sits beside it
  // inert). Each host keeps its own always-mounted pair, so none is re-parented, hence unmounted, when a drawer opens or
  // closes, and the pair fades out with the drawer instead of vanishing with it (#2255).
  const dialogHost = openAgent ? 'agent' : openGroup ? 'group' : managedUser ? 'user' : 'screen';
  if (confirmation) lastConfirmation.current = confirmation;
  const shownConfirmation = confirmation ?? lastConfirmation.current;
  const confirmDialog = host => (
    <Dialog open={!!confirmation && host === dialogHost} onOpenChange={open => { if (!busy && !open) setConfirmation(null); }} title={shownConfirmation?.title || 'Confirm change'}
      description={shownConfirmation?.description} footer={<><Button disabled={disabled} onClick={() => setConfirmation(null)}>Cancel</Button>
        <Button variant="danger" disabled={disabled || !acknowledged} onClick={() => void mutate(confirmation.route, confirmation.value, false, outcome => {
          setConfirmation(current => outcome.refused && current ? { ...current, error: outcome.message } : null);
        })}>Confirm change</Button></>}>
      <Checkbox label="I understand the access and revocation consequences" checked={acknowledged} onCheckedChange={setAcknowledged} disabled={disabled} />
      {shownConfirmation?.error && <Banner status="danger" title="Not changed" announce>{shownConfirmation.error}</Banner>}
    </Dialog>
  );
  // The token is not kept for the fade: it leaves the page as soon as it is cleared, only the empty dialog fades.
  const secretDialog = host => (
    <Dialog open={!!secret && host === dialogHost} onOpenChange={open => { if (!open) clearSecret(); }} title="Save this credential now"
      description="This token is shown once. Closing, hiding this page or signing out clears it. A new credential has not yet been verified with a client."
      footer={<><Button onClick={clearSecret}>I have saved it</Button><Button onClick={onSignOut}>Sign out</Button></>}>
      {secret && <div className="hm-identity-stack" data-agent-flow>
        <Field label="One-time token">
          <Input type={secret.revealed ? 'text' : 'password'} value={secret.value} readOnly autoComplete="off" spellCheck={false} />
        </Field>
        <div className="hm-identity-inline">
          <Button onClick={() => setSecret(current => current && { ...current, revealed: !current.revealed })}>
            {secret.revealed ? 'Hide token' : 'Show token'}
          </Button>
          <Button onClick={async () => {
            const value = exposed.current;
            if (value) {
              try { await navigator.clipboard.writeText(value); }
              catch (_) { /* Show token also allows manual copying. */ }
            }
          }}>Copy token</Button>
        </div>
        <p>Credential {secret.credentialId}</p><p>MCP endpoint: {location.origin}/mcp</p>
      </div>}
    </Dialog>
  );
  // Tenants has no tabs: its panel is the whole screen (same panel, same busy lock and refusal path as before).
  // It draws this client's outcome line itself, inside its drawer while one is open (#2191), with a refusal as a DS Banner.
  const tenantsStatus = <>{uncertainty}{error && <Banner status="danger" title="Not changed" announce>{error}</Banner>}{message && <p role="status">{message}</p>}</>;
  const tenantsPanel = <TenantsPanel session={identity} disabled={disabled} onBusyChange={setTenantsBusy} users={view.users} refreshKey={revision}
    onChanged={() => setRevision(old => old + 1)} status={tenantsStatus}
    // Membership changes are access actions (#1768): the same retry, refusal and step-up path.
    changeMember={(value, settled) => mutate('reductions', value, false, settled)} />;
  if (tenantsScreen) return <section className="hm-identity-access" aria-label={title}>
    {header}{loading && <p role="status">Refreshing current access. Actions are temporarily unavailable.</p>}
    {tenantsPanel}
  </section>;
  // The user drawer (#2228) stays mounted and is driven by `open`, so the DS Drawer slides in and out: it only animates when its
  // `open` prop changes, and one mounted already open, or unmounted on close, jumps. The last user shown stays rendered while it
  // slides out, so its content does not empty. Dialogs opened from it are mounted only while it is open; once it is not, the
  // screen draws a pending one-time setup access or confirmation itself (as for the group drawer).
  // What the drawer says about the last request: an unconfirmed result and a refusal as DS Banners (as in its dialogs), a confirmation as a note.
  const userStatus = <>{uncertainty}
    {error && <Banner status="danger" title="Not changed" announce>{error}</Banner>}{message && <p role="status">{message}</p>}
    {localAccounts.error && <Banner status="danger" title="Not changed" announce>{localAccounts.error}</Banner>}{localAccounts.notice && <p role="status">{localAccounts.notice}</p>}</>;
  const userDrawer = !account && operator && <Drawer open={!!managedUser} title={shownUser?.display_email ?? ''} description="Profile, sign-in, deployment role and access"
    closeLabel="Close user drawer" onOpenChange={open => { if (!open && !userBusy) closeUser(); }}
    footer={shownUser && <>
      {/* Delete is the drawer's only solid danger button; suspension and every other action are plain. */}
      {shownUser.status !== 'deleted' && shownUser.user_id !== view.user_id && <Button variant="danger" disabled={disabled} onClick={() => reduce('Delete user',
        `Permanently delete the account for ${shownUser.display_email} across all tenants? Sign-in stops and sessions, grants and linked credentials are revoked. The record, email reservation and stored data are retained.`,
        { tag: 'principal_reduce', principal_kind: 'user', principal_id: shownUser.user_id, terminal_status: 'deleted' })}>Delete user…</Button>}
      {shownUser.status === 'active' && shownUser.user_id !== view.user_id && <Button disabled={disabled} onClick={() => reduce('Suspend user',
        'Sessions and linked agents lose access. Their personal space and stored data are retained; unrelated standalone agents are unaffected.',
        { tag: 'principal_reduce', principal_kind: 'user', principal_id: shownUser.user_id, terminal_status: 'suspended' })}>Suspend user…</Button>}
      <DrawerClose disabled={userBusy}>Close</DrawerClose>
    </>}>
    {/* A refusal, a notice or an unconfirmed result shows here, with the drawer left open. */}
    {shownUser && <ManagedUser row={shownUser} self={shownUser.user_id === view.user_id} groups={userGroups(shownUser)} disabled={disabled}
      localAccounts={localAccounts} edit={mode => setUserForm({ mode, row: shownUser })} grant={() => setUserForm({ mode: 'grant', row: shownUser })}
      reduce={reduce} status={userStatus} mergeable={!!shownUser.email_revision && shownUser.user_id !== view.user_id && mergeTargets(shownUser).length > 0}
      mergedInto={view.users.find(user => user.user_id === shownUser.merged_into_user_id)?.display_email} />}
    {/* Edit and grant stay design-system dialogs over the drawer; a refusal shows in the dialog, the drawer stays open. Like the
        drawer they stay mounted and are driven by `open`, so they fade in and out (a dialog mounted already open does not). */}
    {formRow && <>
      <ActionDialog open={userForm?.mode === 'display-name'} busy={disabled} resetOnClose
        onOpenChange={open => { if (!open) setUserForm(null); }}
        title="Edit name" submit="Save"
        description={formRow.display_email}
        fields={[{ name: 'displayName', label: 'Name', maxLength: 256, default: formRow.display_name || '', validate: nameProblem }]}
        onSubmit={(values, settled) => mutate('reductions', {
          tag: 'user_display_name_set', user_id: formRow.user_id,
          display_name: values.displayName.trim(), expected_revision: formRow.display_name_revision,
        }, false, settled)} />
      <ActionDialog open={userForm?.mode === 'email'} busy={disabled} resetOnClose
        onOpenChange={open => { if (!open) setUserForm(null); }}
        title="Edit user email" submit="Save email"
        description={`Change the address for ${formRow.display_email}. ${formRow.status === 'pending'
          ? 'For an unlinked imported or installed user, someone signing in with the new verified address can claim this account and its existing access. Verify the address before saving.'
          : 'A verified identity provider may update it again at the next sign-in.'}`}
        fields={[{ name: 'email', label: 'Email', type: 'email', maxLength: 254, default: formRow.display_email }]}
        onSubmit={(values, settled) => mutate('reductions', { tag: 'user_email_set', user_id: formRow.user_id,
          email: values.email.trim(), expected_revision: formRow.email_revision }, false, settled)} />
      <ActionDialog open={userForm?.mode === 'merge'} busy={disabled} resetOnClose
        onOpenChange={open => { if (!open) setUserForm(null); }}
        title="Merge account" submit="Merge account"
        description={`${formRow.status === 'deleted' ? `${formRow.display_email} stays deleted.` : `The account for ${formRow.display_email} is permanently deleted: its sign-in, sessions, grants and agent credentials stop.`} Claude Auto-connect with this address then connects as the account you choose. Personal-space notes are not moved.`}
        fields={[{ name: 'into', label: 'Account to keep', options: mergeTargets(formRow).map(row => option(row.user_id, row.display_email)) },
          { name: 'acknowledged', label: 'I checked that both accounts belong to the same person', checkbox: true }]}
        canSubmit={values => !!values.into && values.acknowledged === true}
        onSubmit={(values, settled) => mutate('reductions', { tag: 'user_merge', user_id: formRow.user_id,
          into_user_id: values.into, expected_revision: formRow.email_revision, expected_into_user_id: formRow.merged_into_user_id ?? null }, false, settled)} />
      <ActionDialog open={userForm?.mode === 'grant'} busy={disabled} resetOnClose
        onOpenChange={open => { if (!open) setUserForm(null); }}
        title="Grant operator access" submit="Grant operator access"
        description={`Give ${formRow.display_email} operator access to the entire deployment, beyond this tenant. The role takes effect at their next sign-in. If they are signed in, the Portal will ask them to sign out and sign in again.`}
        fields={[{ name: 'purpose', label: 'Purpose' }]}
        onSubmit={(values, settled) => mutate('deployment-grants', { target_kind: 'user', target_id: formRow.user_id, purpose: values.purpose.trim() }, false, settled)} />
    </>}
    {confirmDialog('user')}{secretDialog('user')}{managedUser && localAccounts.dialogs}
  </Drawer>
  return <section className="hm-identity-access" aria-label={title}>
    {header}
    {!account && <Banner status="information" title={tab === 'agents' ? 'Agent creation and grants' : 'Users & Groups'}>Agent creation and resource grants are separate from credential issuance. New people are admitted by a configured provider, or created as local users by an operator in Users; this flow sends no invitation.</Banner>}
    {partialNotice(view) && <Banner status="warning" title="Large access inventory">{partialNotice(view)}</Banner>}
    {summary}{!openAgent && !openGroup && !managedUser && status}{loading && <p role="status">Refreshing current access. Actions are temporarily unavailable.</p>}
    {/* A tab this person's rights do not offer returns to the screen's first one. */}
    {!current && <Redirect to={`#/${scope}`} />}
    <Tabs value={current || tabs[0][0]} onValueChange={onTab}><div className="hm-identity-tabs"><TabsList aria-label={account ? 'Account sections' : 'Identity administration'}>
      {tabs.map(([value, label]) => <Tab key={value} value={value}>{label}</Tab>)}
    </TabsList></div>
      {account && <TabsPanel value="personal">
        <ConfigSection title="Your personal space" className="hm-account-personal"
          description="Private from other ordinary users. Deployment operators retain their documented access. Suspension preserves your data.">
          {/* The store session read names the state (#1749 3bbb789a); the space itself opens on its ordinary route. */}
          {identity.personal_space !== undefined ? <PersonalState state={identity.personal_space} space={view.personal_spaces[0]?.space_id} /> : <>
            {/* Ledger runtime: initialization and bounded Short/Mid pages through the dedicated routes, until #1731. */}
            {view.personal_spaces.map(row => <p key={row.binding_id || row.space_id} className="hm-account-personal-row"><strong>{row.space_id}</strong> <Status value={row.provisioning_state} /></p>)}
            <div className="hm-identity-actions"><Button disabled={disabled} onClick={async () => {
              if (inFlight.current) return;
              inFlight.current = true; setBusy(true); setError('');
              try { const result = await request('personal-space', {}); if (alive.current) { setMessage(result.status === 'committed' ? 'Your personal space is ready.' : 'Personal-space initialization is not confirmed.'); setRevision(old => old + 1); } }
              catch (failure) { if (alive.current) setError(failure.message); }
              finally { inFlight.current = false; if (alive.current) setBusy(false); }
            }}>Open or initialize personal space</Button>
            {view.personal_spaces.some(row => row.provisioning_state === 'committed') && <>
              <Button disabled={disabled} onClick={() => void readPersonal('short')}>Read personal Short</Button>
              <Button disabled={disabled} onClick={() => void readPersonal('mid')}>Read personal Mid</Button></>}</div>
            {personal && <section aria-label="Personal memory content" className="hm-identity-stack"><h3>{personal.tier === 'short' ? 'Recent personal notes' : 'Personal memory bank'}</h3>
              {(personal.tier === 'short' ? personal.result.notes : personal.result.files)?.map((row, index) => <Collapsible key={`${row.filename || index}:${row.offset || 0}`}
                title={`${row.filename}${row.offset ? ` — from character ${row.offset}` : ''}${row.complete === false ? ' — continued on the next page' : ''}`}><pre className="hm-identity-content">{row.content}</pre>
              </Collapsible>)}
              {!(personal.tier === 'short' ? personal.result.notes : personal.result.files)?.length && <p>No content in this tier yet.</p>}
              {personal.result.next_cursor && <div><Button disabled={disabled} onClick={() => void readPersonal(personal.tier, personal.result.next_cursor)}>Read next content page</Button></div>}
              <p className="hm-identity-muted">Content may change between pages. Read Short or Mid again to restart.</p>
            </section>}
          </>}
        </ConfigSection>
        <ConfigSection title="Granted rights" description="Rights assigned to your account at the last access check. Your current session or an agent credential may have fewer permissions.">
          <Records title="Granted rights" empty={view.users.find(row => row.user_id === view.user_id)?.effective_rights ? 'No granted rights' : RIGHTS_OMITTED}
            rows={view.users.find(row => row.user_id === view.user_id)?.effective_rights || []}
            columns={[['Resource', row => `${row.resource_kind || 'space'}: ${row.resource_id || row.space_id}`], ['Actions', row => row.actions.join(', ')]]} />
        </ConfigSection>
        <ConfigSection title="Active agent credentials" description="Unexpired credentials for your active agents, based on the last access check. Client connection status is unknown here. Each credential’s access is checked when used.">
          <Records title="Active agent credentials" empty="No active agent credentials" rows={activeCredentials}
            columns={[['Agent', row => <SpacePerson name={activeAgents.get(row.principal_id)} />], ['Credential', row => describedCredential(row, accountTokenLabel(row, 'OAuth credential'))],
              ['Expires', credentialExpiry]]} />
        </ConfigSection>
      </TabsPanel>}
      {oauthAdmin && <TabsPanel value="oauth-clients">
        <OAuthClients key={identity.tenant_id} tenantId={identity.tenant_id} disabled={disabled}
          refreshKey={revision} onBusyChange={setTenantsBusy} />
      </TabsPanel>}
      {claudeAdmin && <TabsPanel value="claude-auto-connect">
        <ClaudeAutoConnect key={identity.tenant_id} tenantId={identity.tenant_id} disabled={disabled}
          refreshKey={revision} onBusyChange={setTenantsBusy} />
      </TabsPanel>}
      <TabsPanel value="agents">
        <ConfigSection title="Agents" description={operator ? 'Standalone is the default. The administrative creator is recorded separately from any optional associated user.' : 'Agents linked to your account. They never exceed your current access.'}
          action={operator ? form({ title: 'Create agent', primary: true, fields: [
              { name: 'name', label: 'Agent name', maxLength: 128, validate: nameProblem },
              { name: 'association', label: 'Association', default: 'none', options: [option('none', 'Standalone — no user'), option('user', 'User')] },
              { name: 'principal', label: 'Associated principal (only for a linked agent)', required: values => values.association === 'user',
                options: values => values.association === 'user' ? principals('user') : [] }, ...operatorCreationResources],
            description: 'Optionally grant one resource now. Grants can be changed later in Memory Operations.',
            onSubmit: send('agents', values => ({ display_name: values.name, association_kind: values.association,
              associated_principal_id: values.association === 'none' ? null : values.principal,
              delegations: values.resource ? [resource(values)] : [] })) })
            : form({ title: 'Create agent', primary: true, size: 'lg', resetOnClose: true, agentFlow: true,
              fields: [{ name: 'name', label: 'Agent name', maxLength: 128, validate: nameProblem }],
              description: 'Creates an agent linked to your current account. It cannot exceed your current access.',
              renderFields: (values, change, disabled) => <AgentSpaceAccess spaces={grantableSpaces} sharedSpaces={sharedSpaces} projects={grantableProjects}
                values={{ ...accessDefaults, ...values }} change={change} disabled={disabled} />,
              canSubmit: values => ownedGrants(values) !== null,
              onSubmit: send('self.agents', values => ({ name: values.name, resources: ownedGrants(values) })) })}
          // A secondary change sits in the section footer: one primary action per section header.
          footer={operator && form({ title: 'Change agent association', fields: [
              { name: 'agent', label: 'Agent', options: options(view.agents.filter(row => view.delegated_reductions_available || row.association_kind !== 'user' || row.associated_principal_id !== view.user_id)) },
              { name: 'association', label: 'New association', options: [option('none', 'Standalone — detach'), option('user', 'User'), option('service_account', 'Service account')] },
              { name: 'principal', label: 'New associated principal', required: false, options: values => principals(values.association).filter(row => view.delegated_reductions_available || values.association !== 'user' || row.value !== view.user_id) },
            ], description: 'The stable agent ID and creator stay unchanged. Existing credentials and grants are invalidated; fresh approval and credentials are required.', submit: 'Review change',
              onSubmit: (values, settled) => { settled({ refused: false }); reduce('Change association', 'Existing credentials and grants will lose access. No data is transferred or deleted.', {
                tag: 'association_change', agent_id: values.agent, expected_association_revision: view.agents.find(a => a.agent_id === values.agent).association_revision,
                new_kind: values.association, new_principal_id: values.association === 'none' ? null : values.principal }); } })}>
          {account ? <Records title="Agents" density="compact" rows={accountAgents} empty="No agents yet" columns={[
              ['Agent', row => <SpacePerson name={row.display_name} />],
              ['Status', row => <Status value={row.status} />],
              ['Spaces by privilege', row => <SpaceAccessCounts agent={row} />],
              ['Actions', row => <Button size="sm" aria-label={`Manage ${row.display_name}`} onClick={() => {
                setDetail(null); setEditAgent(null); setManagedAgentId(row.agent_id);
              }}>Manage</Button>],
            ]} />
            : <Records title="Agents" rows={view.agents} empty="No agents" label={row => row.display_name} {...details} columns={[
              ['Agent', row => <SpacePerson name={row.display_name} />], ['Status', row => <Status value={row.status} />],
              ['Associated with', row => row.association_kind === 'none' ? 'Standalone — no user'
                : row.association_kind === 'user' ? <SpacePerson name={name('user', row.associated_principal_id)} />
                  : `${row.association_kind}: ${name(row.association_kind, row.associated_principal_id)}`],
            ]} details={row => [...agentDetails(row), ['Current rights', <Rights rows={row.effective_rights} />]]}
              menu={row => row.status === 'active' ? [{ label: 'Suspend agent…', danger: true, disabled, onClick: () => reduce('Suspend agent',
                'New access and linked credentials will be denied. Existing data and the agent identity are retained.',
                { tag: 'principal_reduce', principal_kind: 'agent', principal_id: row.agent_id, terminal_status: 'suspended' }) }] : []} />}
        </ConfigSection>
        {!account && <ConfigSection title="Credentials" description="A credential acts with its agent's current grants. The token is shown once; to replace one, issue its replacement, verify your client, then revoke the old one."
          action={issueCredential()}>
          <Records title="Credentials" rows={view.credentials} empty="No credentials" label={row => `${name('agent', row.principal_id)} credential`} {...details} columns={[
            ['Agent', row => describedCredential(row, <SpacePerson name={name('agent', row.principal_id)} />)], ['Expires', credentialExpiry],
            ['State', row => credentialState(row, 'Issued — current authority still applies')],
          ]} details={credentialDetails} menu={credentialMenu} />
        </ConfigSection>}
      </TabsPanel>
      {(showGroups || !account) && <TabsPanel value="groups">
        <ConfigSection title="Groups" description="Members of a group inherit its grants. Open a group to see and change its members."
          action={operator && form({ title: 'Create local group', primary: true, fields: [{ name: 'name', label: 'Group name', maxLength: 256, validate: nameProblem }, { name: 'purpose', label: 'Purpose' }],
            onSubmit: send('groups', values => ({ display_name: values.name, purpose: values.purpose })) })}>
          {/* A group is managed in its own drawer (#2190), like an agent in Account: members, the access it gives, removal. */}
          {/* The list takes focus when the open group is deleted (#2263); the open group's row is marked selected. */}
          <div ref={groupsList} tabIndex={-1} role="group" aria-label="Groups list" className="hm-identity-groups">
            <Records title="Groups" rows={view.groups} empty="No groups" label={row => row.display_name} openLabel="open group"
              selected={row => row.group_id === openGroup?.group_id}
              onOpen={row => {
                openGroupIndex.current = view.groups.indexOf(row);
                setDetail(null); setError(''); setMessage(''); setManagedGroupId(row.group_id);
              }} columns={[
                ['Group', row => <strong>{row.display_name}</strong>], ['State', row => <Status value={row.status} />]]} />
          </div>
        </ConfigSection>
      </TabsPanel>}
      {/* A delegated manager's Projects and rights, under Account. The operator's project management is Memory Operations (#2195). */}
      {showProjects && <TabsPanel value="projects">
        <ConfigSection title="Projects" description="Read, write and manage apply only to the named resource. Resource manage does not authorize provider configuration, standalone agents or deployment administration.">
          <Records title="Projects" rows={view.projects} empty="No projects" label={row => row.display_name} {...details} columns={[
            ['Project', row => <strong>{row.display_name}</strong>], ['State', row => <Status value={row.status} />]]}
            details={row => [['Project ID', row.project_id], ['Your actions', row.actions?.length ? row.actions.join(', ') : 'None']]} />
        </ConfigSection>
        <ConfigSection title="Space project bindings" description="A space inherits the grants of the project it is assigned to. Personal spaces cannot be assigned.">
          <Records title="Space project bindings" rows={view.space_projects} empty="No space is assigned to a project" columns={[
            ['Space', row => row.space_id], ['Project', row => name('project', row.project_id)], ['State', row => <Status value={row.status} />]]} />
        </ConfigSection>
        <ConfigSection title="Resource grants" description="New access from a removed grant is denied first; already admitted work must drain."
          action={manage && form({ title: 'Grant resource access', primary: true, fields: [
            { name: 'kind', label: 'Recipient type', options: ['user', 'agent', 'group', 'service_account'].map(k => option(k, k)) },
            { name: 'recipient', label: 'Recipient ID' },
            ...resourceFields.map(f => ({ ...f, required: true })), { name: 'purpose', label: 'Purpose' },
          ], onSubmit: send('grants', values => ({ recipient_kind: values.kind, recipient_id: values.recipient, resource: resource(values), purpose: values.purpose })) })}>
          <Records title="Resource grants" rows={view.grants} empty="No resource grants" label={row => `${name(row.recipient_kind, row.recipient_id)} on ${row.resource_id}`} {...details} columns={[
            ['Recipient', row => `${row.recipient_kind}: ${name(row.recipient_kind, row.recipient_id)}`], ['Resource', row => `${row.resource_kind}: ${row.resource_id}`],
            ['Granted actions', row => row.actions.join(', ')], ['State', row => <Status value={row.status} />]]}
            details={row => [['Grant ID', row.grant_id], ['Recipient ID', row.recipient_id]]}
            menu={row => canReduceGrant(row) && row.status === 'active' ? [{ label: 'Remove grant…', danger: true, disabled, onClick: () => reduce('Remove grant',
              'New access from this grant is denied first. Already admitted work must drain; data remains retained.', { tag: 'grant_remove', grant_kind: 'resource', grant_id: row.grant_id }) }] : []} />
        </ConfigSection>
      </TabsPanel>}
      {!account && operator && <TabsPanel value="users">
        <ConfigSection title="Users" description="People sign in with a configured identity provider, with a local password and authenticator, or both: one account and the same rights. A matching name or email never merges accounts."
          action={<CreateLocalUser accounts={localAccounts} disabled={disabled} groups={memberGroups} />}>
          {/* With a user drawer open, a local-access refusal or notice shows inside it. */}
          {!managedUser && localAccounts.error && !localAccounts.creating && <p role="alert" className="hm-shell-error">{localAccounts.error}</p>}{!managedUser && localAccounts.notice && <p role="status">{localAccounts.notice}</p>}
          {/* A user is managed in a drawer (#2228), like a group: profile, sign-in, deployment role, rights and the account actions. */}
          <Records title="Users" rows={view.users} empty="No users" label={row => row.display_email} openLabel="open user"
            selected={row => row.user_id === managedUser?.user_id}
            onOpen={row => { setDetail(null); setError(''); setMessage(''); localAccounts.clear(); setManagedUserId(row.user_id); }} columns={[
            ['User', row => <SpacePerson name={row.display_email} />], ['State', row => <Status value={row.status} />],
            ['Sign-in methods', row => row.status === 'deleted' ? '—' : <SignInMethods row={row} />],
            ['Deployment role', row => row.deployment_grant_id ? <Lozenge status={row.status === 'active' ? 'success' : 'neutral'}>
              {row.status === 'active' ? 'Deployment operator' : 'Inactive operator grant'}
            </Lozenge> : '—']]} />
        </ConfigSection>
      </TabsPanel>}
      {!account && operator && <TabsPanel value="providers">
        <ConfigSection title="Identity providers" description="Configure OIDC providers and allowed domains in the server’s OIDC connections file.">
          <Records title="Identity providers" rows={view.providers} empty="No identity providers" label={row => row.display_name} {...details} columns={[
            ['Provider', row => <strong>{row.display_name}</strong>], ['Issuer', row => row.issuer], ['State', row => <Status value={row.status} />]]}
            details={row => [['Connection ID', row.oidc_connection_id], ['Client', row.client_id]]}
            menu={row => row.oidc_connection_id !== identity.connection_id && row.status === 'active' ? [{ label: 'Disable provider…', danger: true, disabled, onClick: () => reduce('Disable identity provider',
              'Its governed users, sessions and linked credentials will lose access. Existing data and bindings remain retained. Operator reconciliation is required before reuse.',
              { tag: 'connection_disable', connection_kind: 'oidc', connection_id: row.oidc_connection_id }) }] : []} />
        </ConfigSection>
      </TabsPanel>}
    </Tabs>
    {/* R1-F1: Security is never unmounted by a tab change. A regenerated set of recovery codes, or an
        authenticator seed, lives in that panel's state and is shown once; Base UI drops inactive panels. */}
    {account && <div role="tabpanel" aria-label="Security" hidden={(current || tabs[0][0]) !== 'security'} className="hm-identity-panel-kept">{securityPanel}</div>}
    {/* The one-time setup access dialog belongs to the screen, not to the Users panel it was opened from: with a user
        drawer open it opens over that drawer instead (two modals stacked from one tree), otherwise here. */}
    {!managedUser && !account && operator && localAccounts.dialogs}
    <Drawer open={!!detail && !managedAgentId && !openGroup && !managedUser} onOpenChange={open => { if (!open) setDetail(null); }} title={detail?.title || 'Details'}>
      {detail?.back && <Button size="sm" onClick={() => setDetail(detail.back)}>Back to agent</Button>}
      {detail && <dl className="hm-identity-details">{detail.items.map(([term, value]) => <div key={term}><dt>{term}</dt><dd>{value}</dd></div>)}</dl>}
    </Drawer>
    {account && tab === 'agents' && issuedToken.shown && <React.Fragment key={issuedToken.instance}>{issueCredential(issuedToken.shown, {
      agentFlow: true,
      cancelLabel: 'Later',
      description: `Agent created. Issue a token for ${issuedToken.shown.display_name}. You can also do this later from the agent's details.`,
      open: issuedToken.open, onOpenChange: open => { if (!open) setNewAgentForToken(null); },
    })}</React.Fragment>}
    <Drawer open={!!openAgent} title={managedAgent?.display_name ?? ''} description="Agent settings, space access and API tokens"
      closeLabel="Close agent drawer" onOpenChange={open => { if (!open && !busy) closeAgent(); }}
      footer={<>
        {!agentDetail && <Button variant="danger" disabled={disabled} onClick={() => confirm('Delete agent',
          `Permanently delete ${managedAgent.display_name}? Its API tokens, OAuth access and grants will be revoked. Its record and stored data are retained.`,
          'self.agents.delete', { agent_id: managedAgent.agent_id, expected_revision: managedAgent.association_revision })}>Delete agent</Button>}
        <DrawerClose disabled={busy}>Close</DrawerClose>
      </>}>
      {managedAgent && <div className="hm-identity-stack hm-account-agent-drawer">
        {status}
        {agentDetail ? <>
          <div><Button size="sm" onClick={event => {
            // Keep focus in the drawer before removing the focused detail button.
            event.currentTarget.closest('[role="dialog"]')?.focus({ preventScroll: true });
            setDetail(null);
          }}>Back to agent</Button></div>
          <h3>{agentDetail.title}</h3>
          <dl className="hm-identity-details">{agentDetail.items.map(([term, value]) => <div key={term}><dt>{term}</dt><dd>{value}</dd></div>)}</dl>
        </> : <>
          <section aria-label="Agent details">
            <div className="hm-account-agent-toolbar">
              <div>
                <span className="hm-identity-muted">Owner</span>
                <div className="hm-identity-inline">{agentOwner(managedAgent)}<Status value={managedAgent.status} /></div>
              </div>
              <Button ref={renameButton} size="sm" disabled={disabled} onClick={() => setEditAgent(managedAgent)}>Rename agent</Button>
            </div>
            <div className="hm-account-agent-id">
              <span className="hm-identity-muted">Agent ID</span>
              <AgentIdentifier id={managedAgent.agent_id} />
            </div>
          </section>
          <ManagedAgentSpaces key={managedAgent.agent_id} agent={managedAgent} view={view} revision={revision}
            disabled={disabled} send={send} confirm={confirm} />
          <section className="hm-identity-stack" aria-label="API tokens">
            <div className="hm-account-agent-toolbar">
              <h3>API tokens</h3>
              {managedAgent.status === 'active' && issueCredential(managedAgent)}
            </div>
            <p className="hm-identity-muted">Tokens use this agent’s current access. Save each new token when it is shown.</p>
            {managedTokens.length ? <Records title="API tokens" density="compact" rows={managedTokens} label={accountTokenLabel} {...details} columns={[
              ['Token', row => describedCredential(row, accountTokenLabel(row))], ['Expires', credentialExpiry],
              ['State', row => {
                const state = credentialState(row);
                return <Lozenge status={tokenStatus[state]}>{state}</Lozenge>;
              }],
            ]} details={credentialIdentityDetails} menu={credentialMenu} /> : <p className="hm-identity-muted">No API tokens yet</p>}
          </section>
        </>}
      </div>}
      {renameAgent.shown && <React.Fragment key={renameAgent.instance}><ActionDialog open={renameAgent.open} busy={disabled} title="Rename agent" submit="Save name" formRef={trackRenameForm}
        description="Renaming can interrupt this agent’s in-progress and queued requests. Check their status before resubmitting failed work."
        onOpenChange={open => { if (!open) setEditAgent(null); }}
        fields={[{ name: 'name', label: 'Agent name', maxLength: 256, default: renameAgent.shown.display_name, validate: nameProblem }]}
        onSubmit={send('self.agents.rename', values => ({ agent_id: renameAgent.shown.agent_id,
          expected_revision: renameAgent.shown.association_revision, name: values.name.trim() }))} /></React.Fragment>}
      {confirmDialog('agent')}{secretDialog('agent')}
    </Drawer>
    <Drawer open={!!openGroup} title={managedGroup?.display_name ?? ''} description="Members and the access this group gives"
      closeLabel="Close group drawer" onOpenChange={open => { if (!open && !busy) closeGroup(); }}
      footer={<>
        {!groupDetail && operator && managedGroup?.status === 'active' && <Button variant="danger" disabled={disabled} onClick={() => reduce('Remove group',
          'Both user and agent memberships lose inherited access. Data and historical identities are retained.',
          { tag: 'group_delete', group_id: managedGroup.group_id })}>Delete group</Button>}
        <DrawerClose disabled={busy}>Close</DrawerClose>
      </>}>
      {/* The agent drawer's layout and spacing; a refusal or an unconfirmed result shows here, with the drawer left open.
          A failure is a DS danger Banner (#2263), its request line with it; the failure text states what happened,
          so the banner claims nothing more in a title (a refresh can fail after a confirmed change). */}
      {managedGroup && <div ref={groupBody} className="hm-identity-stack hm-account-agent-drawer">
        {uncertainty}
        {error ? <Banner status="danger" announce><div className="hm-identity-stack"><p>{error}</p>{message && <p>{message}</p>}</div></Banner>
          // An outcome is a Banner too: success once a change is confirmed, otherwise a warning (pending, recovery,
          // a secret not delivered, local tracking abandoned), each message saying what to check.
          : message && <Banner status={message === confirmedChange ? 'success' : 'warning'} announce>{message}</Banner>}
        {groupDetail ? <>
          <div><Button size="sm" onClick={event => {
            // Keep focus in the drawer before removing the focused detail button.
            event.currentTarget.closest('[role="dialog"]')?.focus({ preventScroll: true });
            setDetail(null);
          }}>Back to group</Button></div>
          <h3>{groupDetail.title}</h3>
          <dl className="hm-identity-details">{groupDetail.items.map(([term, value]) => <div key={term}><dt>{term}</dt><dd>{value}</dd></div>)}</dl>
        </> : <>
          <section aria-label="Group details">
            <div className="hm-account-agent-toolbar">
              <div>
                <span className="hm-identity-muted">State</span>
                <div className="hm-identity-inline"><Status value={managedGroup.status} /></div>
              </div>
            </div>
            <div className="hm-account-agent-id">
              <span className="hm-identity-muted">Group ID</span>
              <AgentIdentifier id={managedGroup.group_id} label="group ID" />
            </div>
          </section>
          <section className="hm-identity-stack" aria-label="Access given by this group">
            <h3>Access given by this group</h3>
            <p className="hm-identity-muted">Every member inherits this access, within the limits of their own current rights.</p>
            {!managedGroup.effective_rights ? <p className="hm-identity-muted">{RIGHTS_OMITTED}</p> : managedGroup.effective_rights.length
              ? <AccessLevels title="Access given by this group" rights={managedGroup.effective_rights} resourceName={resourceName} />
              : <EmptyState headingLevel={4} title="No access given" description="Members get no access through this group until it is granted access to a space or a project." />}
          </section>
          <section className="hm-identity-stack" aria-label="Members">
            <div className="hm-account-agent-toolbar">
              <h3>Members</h3>
              {managedGroup.status === 'active' && (operator || managedGroup.can_manage_members) && form({ title: 'Add member', fields: [
                { name: 'kind', label: 'Member type', options: [option('user', 'User'), option('agent', 'Agent')] },
                { name: 'member', label: operator ? 'Member' : 'Member ID', ...(operator ? { options: values => principals(values.kind) } : {}) },
                ...(!operator ? [{ name: 'association_revision', label: 'Current association revision (agents only)', type: 'number', required: values => values.kind === 'agent' }] : []),
                { name: 'purpose', label: 'Purpose' },
              ], description: `Add a direct member to ${managedGroup.display_name}. Membership never grants deployment operator powers to an agent. Agent memberships remain explicit; linked agents still intersect their user’s current rights.`,
                onSubmit: send('members', values => ({ group_id: managedGroup.group_id, member_kind: values.kind, member_id: values.member,
                  expected_association_revision: values.kind === 'agent' ? (operator ? view.agents.find(a => a.agent_id === values.member).association_revision : Number(values.association_revision)) : null, purpose: values.purpose })) })}
            </div>
            {/* An empty group says so in its own words, and what to do when this person can add a member (#2263). */}
            {!groupMembers.length ? <EmptyState headingLevel={4} title="No members yet"
              description={managedGroup.status === 'active' && (operator || managedGroup.can_manage_members)
                ? 'Add a user or an agent with Add member. Members inherit the access this group gives.'
                : 'Nobody inherits the access this group gives.'} />
            : <Records title="Group members" rows={groupMembers} empty="No members yet"
              label={row => `${name(row.member_kind, row.member_id)} in ${managedGroup.display_name}`} {...details} columns={[
                ['Member', row => <GroupMember kind={row.member_kind} name={name(row.member_kind, row.member_id)} />], ['State', row => <Status value={row.status} />]]}
              details={row => [['Membership ID', row.membership_id], ['Member current rights (all sources)', !row.effective_rights ? RIGHTS_OMITTED : row.effective_rights.length
                ? <AccessLevels title="Member current rights" rights={row.effective_rights} resourceName={resourceName} /> : 'No effective access']]}
              menu={row => canReduceMember(row) && row.status === 'active' ? [{ label: 'Remove membership…', danger: true, disabled, onClick: () => {
                // Where focus goes once this row is removed (#2263): the row then in its place.
                memberFocusIndex.current = view.memberships.filter(member => member.group_id === managedGroup.group_id).indexOf(row);
                reduce('Remove membership', 'Inherited rights through this group will be revoked. Linked agents still intersect their user’s current rights.',
                  { tag: 'membership_remove', membership_id: row.membership_id });
              } }] : []} />}
          </section>
        </>}
      </div>}
      {confirmDialog('group')}{secretDialog('group')}
    </Drawer>
    {confirmDialog('screen')}{secretDialog('screen')}
    {userDrawer}
  </section>;
}
