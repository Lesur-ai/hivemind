import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowClockwiseIcon, Banner, Button, Card, Checkbox, Collapsible, CopyIcon, Dialog, DialogClose, Drawer, DrawerClose,
  EmptyState, Field, Icon, Input, Lozenge, PlusIcon, Select, Spinner, Table, TableBody, TableCell, TableHead,
  TableHeader, TableRow, Textarea,
} from '@lesur-ai/hivemind-ui';
import { CopyButton, Time } from './SpacesView.jsx';
import './mesh-join.css';

// #1875: one Mesh workspace. views-mesh.js publishes a frozen view and owns
// every read, guard, confirmation and the one-time invitation secret. Row
// controls keep the controller's data-action hooks; dialogs forward the
// operator's values to its callbacks, which validate them again. React never
// calls an API and never receives the invitation code.

const at = ms => typeof ms === 'number' ? new Date(ms).toISOString() : '';
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;
const meshHref = spaceId => `#/mesh/${encodeURIComponent(spaceId)}`;

function ActionButtons({ row }) {
  if (!row.actions.length) return <span className="hm-mesh-muted">—</span>;
  return <div className="hm-mesh-actions">{row.actions.map(action => <Button key={action.key} size="sm"
    variant="secondary" data-action="mesh-run-action" data-pair-id={row.pairId}
    data-mesh-action={action.key} aria-label={`${action.label} ${row.role} pairing for ${row.spaceId}`}>{action.label}</Button>)}</div>;
}

function Readiness({ readiness }) {
  return <div className="hm-mesh-stack">
    <div><Lozenge status={readiness.tone}>{readiness.label}</Lozenge></div>
    {readiness.message ? <span className="hm-mesh-muted">{readiness.message}</span> : null}
  </div>;
}

function SourceAction({ spaceId, label }) {
  return label ? <Button size="sm" variant="secondary" data-action="mesh-prepare-source" data-space-id={spaceId}
    aria-label={`${label} for ${spaceId}`}>{label}</Button> : null;
}

function InstanceCard({ view }) {
  const instance = view.instance;
  const note = !instance.healthy
    ? 'This instance reports unhealthy — mutating Mesh actions are unavailable until it recovers.'
    : view.readinessUnavailable
      ? 'Pairing and recovery actions remain available; source actions are hidden until readiness can be loaded.'
      : 'Mesh controls use your current deployment operator authority; each action is checked by the server.';
  return <Card title="This instance" headingLevel={2}
    action={<Lozenge status={instance.healthy ? 'success' : 'danger'}>{instance.healthy ? 'Healthy' : 'Unhealthy'}</Lozenge>}>
    <dl className="hm-mesh-summary hm-mesh-instance">
      <div><dt>Display name</dt><dd>{instance.displayName || '—'}</dd></div>
      <div><dt>Fingerprint</dt><dd className="hm-mesh-copy">{instance.fingerprint
        ? <><span>{instance.fingerprint}</span><CopyButton value={instance.fingerprint} label="instance fingerprint" /></> : '—'}</dd></div>
      <div><dt>Public URL</dt><dd>{instance.publicUrl || '—'}</dd></div>
    </dl>
    <p className="hm-mesh-muted">{note}</p>
  </Card>;
}

function Attention({ view }) {
  if (!view.attention.length) {
    return <Card title="Needs your attention" headingLevel={2}><EmptyState headingLevel={3}
      title={view.historyTruncated ? 'No action in the loaded slice' : 'Nothing needs attention'}
      description={view.historyTruncated ? 'No actionable session appears in the loaded slice; omitted history may still require attention.'
        : 'Every pairing on this instance is settled or has no pending operator action.'} /></Card>;
  }
  return <Card title="Needs your attention" headingLevel={2} description="Pairings waiting for an operator action. Details and diagnostics open with the space.">
    <div className="hm-mesh-table"><Table aria-label="Pairings that need your attention"><TableHeader><TableRow>
      {['Space', 'Role', 'State', 'Updated', 'Action'].map(title => <TableHead key={title}>{title}</TableHead>)}
    </TableRow></TableHeader><TableBody>{view.attention.map(row => <TableRow key={row.pairId}>
      <TableCell data-label="Space"><a className="hm-mesh-link" href={meshHref(row.spaceId)}>{row.spaceId}</a></TableCell>
      <TableCell data-label="Role">{row.role}</TableCell>
      <TableCell data-label="State"><Lozenge status={row.tone}>{row.stateLabel}</Lozenge></TableCell>
      <TableCell data-label="Updated"><Time value={at(row.updatedMs)} /></TableCell>
      <TableCell data-label="Action"><ActionButtons row={row} /></TableCell>
    </TableRow>)}</TableBody></Table></div>
  </Card>;
}

function Spaces({ view }) {
  const selected = view.selected?.spaceId;
  if (!view.spaces.length) {
    return <Card title="Spaces" headingLevel={2}><EmptyState headingLevel={3}
      title={view.historyTruncated ? 'No space in the loaded slice' : 'No committed spaces reported'}
      description={view.historyTruncated ? 'Omitted pairing history may still name other spaces.' : 'Refresh after creating a local space.'} /></Card>;
  }
  return <Card title="Spaces" headingLevel={2} description="Readiness to share each space and its latest pairing. Open a space for members, history and actions.">
    <div className="hm-mesh-table"><Table aria-label="Mesh spaces"><TableHeader><TableRow>
      {['Space', 'Readiness', 'Latest pairing', 'Action'].map(title => <TableHead key={title}>{title}</TableHead>)}
    </TableRow></TableHeader><TableBody>{view.spaces.map(row => <TableRow key={row.spaceId} data-selected={row.spaceId === selected ? '' : undefined}>
      <TableCell data-label="Space"><a className="hm-mesh-link" href={meshHref(row.spaceId)} aria-current={row.spaceId === selected ? 'true' : undefined}>{row.spaceId}</a></TableCell>
      <TableCell data-label="Readiness"><Readiness readiness={row.readiness} /></TableCell>
      <TableCell data-label="Latest pairing">{row.latest ? <div className="hm-mesh-stack">
        <div><Lozenge status={row.latest.tone}>{row.latest.stateLabel}</Lozenge> <span className="hm-mesh-muted">{row.latest.role}</span></div>
        <span className="hm-mesh-muted">{view.historyTruncated ? `${plural(row.pairingCount, 'loaded session')}` : plural(row.pairingCount, 'session')}
          {row.attentionCount ? ` · ${row.attentionCount} need${row.attentionCount === 1 ? 's' : ''} attention` : ''}</span>
      </div> : <span className="hm-mesh-muted">{view.historyTruncated ? 'None in the loaded slice' : 'No pairing'}</span>}</TableCell>
      <TableCell data-label="Action">{row.sourceAction ? <SourceAction spaceId={row.spaceId} label={row.sourceAction} /> : <span className="hm-mesh-muted">—</span>}</TableCell>
    </TableRow>)}</TableBody></Table></div>
  </Card>;
}

function Diagnostics({ row }) {
  return <Collapsible title="Diagnostics" className="hm-mesh-diagnostics">
    <dl className="hm-mesh-summary">{row.diagnostics.map(item => <div key={item.label}><dt>{item.label}</dt>
      <dd>{item.value || <span className="hm-mesh-muted">—</span>}</dd></div>)}</dl>
  </Collapsible>;
}

function Members({ members }) {
  if (members.phase === 'loading') return <div role="status" className="hm-mesh-loading"><Spinner decorative size="sm" /> Loading members…</div>;
  if (members.phase === 'unavailable') return <p className="hm-mesh-muted">Members are not loaded while Mesh is unavailable.</p>;
  if (members.phase === 'error') return <Banner status="danger" title="Couldn't load members">{members.error}</Banner>;
  return <div className="hm-mesh-fields">
    {members.metadataTruncated ? <Banner status="warning" title="Pairing metadata is truncated">Membership is authoritative, but fingerprints, endpoints, scopes, and pairing-derived actions may be missing from this bounded diagnostic slice.</Banner> : null}
    {members.rows.length ? <ul className="hm-mesh-pairings" aria-label="Active members">{members.rows.map((member, index) => <li key={`${member.fingerprint}:${index}`}>
      <div className="hm-mesh-pairing-head"><strong>{member.displayName || <span className="hm-mesh-muted" title="No display name set for this peer">No display name</span>}</strong></div>
      <dl className="hm-mesh-summary">
        <div><dt>Fingerprint</dt><dd>{member.fingerprint ? <span className="hm-mesh-copy"><span>{member.fingerprint}</span>
          <CopyButton value={member.fingerprint} label="member fingerprint" /></span> : <span className="hm-mesh-muted">—</span>}</dd></div>
        <div><dt>Endpoint</dt><dd>{member.endpoint || <span className="hm-mesh-muted">—</span>}</dd></div>
        <div><dt>Scopes</dt><dd>{member.scopes.length ? member.scopes.join(', ') : <span className="hm-mesh-muted">full (unrestricted)</span>}</dd></div>
      </dl>
      {member.evictPairId ? <div className="hm-mesh-actions"><Button size="sm" variant="secondary" data-action="mesh-run-action" data-pair-id={member.evictPairId}
        data-mesh-action="force-evict-member" aria-label={`Force-evict member ${member.displayName || member.fingerprint || 'without a name'}`}>Force-evict</Button></div> : null}
    </li>)}</ul> : <p className="hm-mesh-muted">No active members.</p>}
  </div>;
}

function SpaceDetail({ view, selected }) {
  if (selected.invalid) return <Banner status="danger" title="Invalid space id">Check the address; Mesh space ids use letters, digits, hyphens and underscores.</Banner>;
  const members = selected.members;
  const truncated = view.historyTruncated;
  return <div className="hm-mesh-detail">
    {view.phase === 'ready' && !view.available ? <Banner status="warning" title="Mesh is unavailable">Mesh is not available on this instance or for this session. Actions stay hidden; refresh to retry.</Banner> : null}
    <section aria-labelledby="meshDetailStatus" className="hm-mesh-fields">
      <h3 id="meshDetailStatus">Sharing</h3>
      <dl className="hm-mesh-summary hm-mesh-facts">
        <div><dt>Source readiness</dt><dd><Readiness readiness={selected.readiness} /></dd></div>
        <div><dt>Membership epoch</dt><dd>{members.phase === 'ok' && members.membershipEpoch ? members.membershipEpoch : '—'}</dd></div>
        <div><dt>Active members</dt><dd>{members.phase === 'ok' ? String(members.rows.length) : '—'}</dd></div>
        <div><dt>{truncated ? 'Loaded pairing sessions' : 'Pairing sessions'}</dt><dd>{String(selected.pairings.length)}</dd></div>
      </dl>
      {selected.canInvite || selected.sourceAction || view.canJoin ? <div className="hm-mesh-actions">
        {selected.canInvite ? <Button size="sm" variant="primary" data-action="mesh-create-invitation" data-space-id={selected.spaceId}><Icon icon={PlusIcon} />Create invitation</Button> : null}
        <SourceAction spaceId={selected.spaceId} label={selected.sourceAction} />
        {view.canJoin ? <Button size="sm" variant="secondary" data-action="mesh-accept-invitation" data-space-id={selected.spaceId}>Join with an invitation code</Button> : null}
      </div> : null}
    </section>
    <section aria-labelledby="meshDetailPairings" className="hm-mesh-fields">
      <h3 id="meshDetailPairings">Pairing history</h3>
      {truncated ? <Banner status="warning" title="Pairing history is truncated">Only a bounded diagnostic slice is shown. An absent session or action in this view is not authoritative.</Banner> : null}
      {selected.pairings.length ? <ul className="hm-mesh-pairings" aria-label="Pairing history">{selected.pairings.map(row => <li key={row.pairId}>
        <div className="hm-mesh-pairing-head"><Lozenge status={row.tone}>{row.stateLabel}</Lozenge>
          <span>{row.role === 'source' ? 'This instance shares' : row.role === 'target' ? 'This instance joins' : row.role}</span>
          <span className="hm-mesh-muted"><Time value={at(row.updatedMs)} /></span></div>
        <ActionButtons row={row} />
        <Diagnostics row={row} />
      </li>)}</ul> : <p className="hm-mesh-muted">{truncated ? 'No session for this space in the loaded slice.' : 'No pairing sessions for this space.'}</p>}
    </section>
    <section aria-labelledby="meshDetailMembers" className="hm-mesh-fields">
      <h3 id="meshDetailMembers">Members</h3>
      <Members members={members} />
    </section>
    <section aria-labelledby="meshDetailPolicy" className="hm-mesh-fields">
      <h3 id="meshDetailPolicy">Signed policy export</h3>
      <p className="hm-mesh-muted">Not available yet in this build. The Mesh protocol reserves an optional signed policy export for an external Git mirror; there is no server-side implementation to call yet.</p>
    </section>
  </div>;
}

function MeshDialog({ dialog }) {
  const [typed, setTyped] = useState('');
  const [reason, setReason] = useState('');
  const [quiesced, setQuiesced] = useState(false);
  const [commit, setCommit] = useState(false);
  const [source, setSource] = useState(dialog.selected || '');
  // As with the console's former modals, only Escape and the dialog's own
  // controls dismiss it: a stray press outside never discards the operator's
  // input or a one-time invitation code.
  const outside = useRef(false);
  useEffect(() => {
    const pointer = event => { outside.current = !event.target.closest?.('[data-slot="dialog-popup"]'); };
    const key = () => { outside.current = false; };
    document.addEventListener('pointerdown', pointer, true);
    document.addEventListener('keydown', key, true);
    return () => { document.removeEventListener('pointerdown', pointer, true); document.removeEventListener('keydown', key, true); };
  }, []);
  const onOpenChange = open => {
    const fromOutside = outside.current;
    outside.current = false;
    if (!open && !fromOutside && dialog.dismissible) dialog.dismiss();
  };
  const cancel = <DialogClose disabled={!dialog.dismissible || dialog.busy}>Cancel</DialogClose>;
  const error = dialog.error ? <Banner status="danger" title="Operation refused" announce>{dialog.error}</Banner> : null;
  const confirmation = label => <Field label={<>Type <code>{label}</code> to confirm</>}>
    <Input value={typed} autoComplete="off" spellCheck={false} data-1p-ignore="" data-lpignore="true"
      onChange={event => setTyped(event.target.value)} disabled={dialog.busy} /></Field>;
  if (dialog.kind === 'secret') {
    return <Dialog open title={dialog.label} onOpenChange={onOpenChange} closeLabel="Close and clear the invitation code"
      footer={<Button variant="primary" onClick={() => dialog.confirm()}>I have saved it</Button>}>
      <div className="hm-mesh-fields">
        <Banner status="warning" title="Shown once">This code contains a one-time secret. Copy it now and send it to the other administrator through a trusted channel — it is shown once and can never be retrieved again.</Banner>
        <p className="hm-mesh-label">Invitation code</p>
        {/* The controller writes and clears this text; React owns no child here. */}
        <div id="meshInvCode" className="hm-mesh-secret" ref={dialog.bindCode} />
        <div className="hm-mesh-actions"><Button variant="secondary" id="meshInvCopyBtn" onClick={() => dialog.copy()}><Icon icon={CopyIcon} />Copy invitation code</Button></div>
        <dl className="hm-mesh-summary"><div><dt>Source fingerprint</dt><dd>{dialog.sourceFingerprint || '—'}</dd></div></dl>
        <p className="hm-mesh-muted">Expires in 1 hour if unused.</p>
      </div>
    </Dialog>;
  }
  if (dialog.kind === 'create') {
    const ready = dialog.sources.length > 0;
    return <Dialog open title={dialog.label} onOpenChange={onOpenChange}
      description={ready ? 'Creates a one-time invitation valid for 1 hour. The other administrator pastes it to accept.' : undefined}
      footer={ready ? <>{cancel}<Button variant="primary" disabled={dialog.busy || !source}
        onClick={() => { void dialog.confirm({ spaceId: source, commit }); }}>{dialog.busy ? 'Creating…' : 'Create invitation'}</Button></> : <DialogClose>Close</DialogClose>}>
      <div className="hm-mesh-fields">
        {ready ? <>
          <Field label="Ready source space"><Select aria-label="Ready source space" value={source} disabled={dialog.busy}
            onValueChange={value => setSource(value ?? '')} options={dialog.sources.map(spaceId => ({ value: spaceId, label: spaceId }))} /></Field>
          <Checkbox label="Grant commit scope (in addition to read)" checked={commit} disabled={dialog.busy} onCheckedChange={setCommit} />
        </> : <p>No space is currently ready to create an invitation. Spaces that need preparation are listed in the workspace with their reason.</p>}
        {error}
      </div>
    </Dialog>;
  }
  if (dialog.kind === 'prepare') {
    const allowed = typed === dialog.spaceId && quiesced && !dialog.busy;
    return <Dialog open title={dialog.label} onOpenChange={onOpenChange}
      footer={<>{cancel}<Button variant="primary" disabled={!allowed}
        onClick={() => { void dialog.confirm({ typed, quiesced }); }}>{dialog.busy ? 'Working…' : dialog.label}</Button></>}>
      <div className="hm-mesh-fields">
        <p><strong>One-way transition in v1.4.1.</strong> This preserves the existing space content and adds Project Mesh coordination state. It cannot be reverted to local-only.</p>
        <p>Stop every agent, consolidation, restore, repair, garbage collection, and other writer for this space before continuing. Preparation does not claim that every shared write is currently serviceable.</p>
        {confirmation(dialog.spaceId)}
        <Checkbox label="I confirm that every same-space writer and maintenance job is quiesced." checked={quiesced}
          disabled={dialog.busy} onCheckedChange={setQuiesced} />
        {error}
      </div>
    </Dialog>;
  }
  const allowed = !dialog.busy && (!dialog.typed || typed === dialog.typed);
  return <Dialog open title={dialog.label} onOpenChange={onOpenChange} description={dialog.body}
    footer={<>{cancel}<Button variant={dialog.destructive ? 'danger' : 'primary'} disabled={!allowed}
      onClick={() => { void dialog.confirm({ typed, reason }); }}>{dialog.busy ? 'Working…' : dialog.verb}</Button></>}>
    <div className="hm-mesh-fields">
      {dialog.warning ? <Banner status="danger" title={dialog.warning} /> : null}
      {dialog.typed ? confirmation(dialog.typed) : null}
      {dialog.reason ? <Field label="Reason (for the audit trail, optional)"><Textarea value={reason} minRows={2}
        disabled={dialog.busy} onChange={event => setReason(event.target.value)} /></Field> : null}
      {error}
    </div>
  </Dialog>;
}

export function MeshWorkspace({ view }) {
  const ready = view.instance && (view.phase === 'ready' || view.refreshing);
  // A dialog opened from the drawer nests inside it, so focus stays trapped
  // in the topmost layer and closing it returns to the drawer.
  const dialog = view.dialog ? <MeshDialog key={view.dialog.generation} dialog={view.dialog} /> : null;
  return <section className="hm-mesh-join hm-mesh-workspace" aria-labelledby="meshWorkspaceHeading" data-mesh-workspace="react">
    <header className="hm-mesh-heading hm-mesh-workspace-heading">
      <div><h1 id="meshWorkspaceHeading" tabIndex={-1}>Project Mesh</h1>
        <p className="hm-mesh-muted">Share spaces with other Hivemind instances, follow pairings and recover members.</p></div>
      {view.phase !== 'unauthorized' ? <div className="hm-mesh-actions">
        <Button variant="secondary" data-action="mesh-refresh"><Icon icon={ArrowClockwiseIcon} />Refresh</Button>
        {view.canJoin ? <Button variant="secondary" data-action="mesh-accept-invitation">Join a shared space</Button> : null}
        {view.canCreate ? <Button variant="primary" data-action="mesh-create-invitation"><Icon icon={PlusIcon} />Create invitation</Button> : null}
      </div> : null}
    </header>
    {view.phase === 'unauthorized' ? <Banner status="warning" title="Operator authority required">Requires deployment operator authority.</Banner> : null}
    {view.phase === 'loading' && !view.instance ? <div role="status" className="hm-mesh-loading"><Spinner decorative size="sm" /> Loading Mesh status…</div> : null}
    {view.phase === 'unavailable' ? <Banner status="warning" title="Mesh is unavailable">Mesh is not available on this instance or for this session.</Banner> : null}
    {ready ? <>
      {view.refreshing ? <p role="status" className="hm-mesh-loading"><Spinner decorative size="sm" /> Refreshing Mesh status… Actions return when it is current.</p> : null}
      <InstanceCard view={view} />
      {view.historyTruncated ? <Banner status="warning" title="Pairing history is truncated">Only a bounded diagnostic slice is shown. An absent session or action in this view is not authoritative.</Banner> : null}
      {view.readinessUnavailable ? <Banner status="warning" title="Source readiness is unavailable">{view.readinessNotice}</Banner> : null}
      <Attention view={view} />
      <Spaces view={view} />
    </> : null}
    {/* An unauthorized or unavailable Mesh has no space detail to open. */}
    {view.selected && (view.phase === 'loading' || view.phase === 'ready') ? <Drawer open title={view.selected.spaceId} description="Mesh space" closeLabel="Close space details"
      onOpenChange={open => { if (!open) view.closeDetail(); }} footer={<DrawerClose>Close</DrawerClose>}>
      {ready || view.selected.invalid ? <SpaceDetail view={view} selected={view.selected} />
        : <div role="status" className="hm-mesh-loading"><Spinner decorative size="sm" /> Loading Mesh status…</div>}
      {dialog}
    </Drawer> : dialog}
  </section>;
}
