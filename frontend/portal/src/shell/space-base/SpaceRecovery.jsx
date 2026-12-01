import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Badge, Banner, Button, Card, Dialog, DialogClose, Drawer, DrawerClose, EmptyState, Field, Input, Lozenge, Spinner,
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@lesur-ai/hivemind-ui';
import { backupRows, bindTarget, canDownload, canDeleteSpace, canCreateBackup, canManageBackup, createReceiptStore, DELETABLE, DOWNLOADABLE,
  recoveryActions, recoveryReaders, sameTarget, STATE_LABELS, TERMINAL } from './recovery.js';
import { BackupDetails } from '../BackupsView.jsx';
import { localCaller } from './local-caller.js';
import './space-recovery.css';

const MESH_LABELS = new Set(['hivemind_healthy', 'hivemind_blocked', 'unsafe', 'resync_required']);
const LOZENGE = { complete: 'success', restored: 'success', legacy: 'warning', unverified: 'warning', failed: 'danger', recovery_required: 'danger' };
const size = bytes => typeof bytes !== 'number' || bytes < 0 ? '—' : bytes < 1024 ? `${bytes} B`
  : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
const instant = value => typeof value === 'string' && value && typeof window.fmtTimestamp === 'function'
  ? window.fmtTimestamp(value).text : '—';
const count = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : 'unknown';

// #2118 R1: a historical restore needs the space to be absent, so it is no action of
// a live space; it runs from Create space once the space is deleted.
const TITLES = { create: 'Create a complete backup', delete: 'Delete this backup', space: 'Delete this space' };
const VERBS = { create: 'Create backup', delete: 'Delete backup', space: 'Delete space' };
const ACTIONS = { create: 'recoveryCreate', delete: 'recoveryDelete', space: 'recoverySpaceDelete' };
const TYPED = new Set(['delete', 'space']);
const UNKNOWN_TITLES = { delete: 'Backup deletion outcome unknown', space: 'Space deletion outcome unknown' };

function Outcome({ kind, view, focusRef, onDismiss }) {
  if (view.outcome === 'confirmed') {
    const r = view.result || {};
    const text = kind === 'create' ? (r.coverage === 'SHORT/MID' ? 'Personal backup created. You can download it from the list.'
      : 'Backup accepted. Its actual progress appears in the list; writes to this space pause during capture.')
      : kind === 'delete' ? 'Backup deleted. Space data is unchanged.'
        : `Space deleted (${count(r.files_deleted)} files, ${count(r.access_grants_removed)} access grants removed).`;
    return <div ref={focusRef} tabIndex={-1} className="hm-space-recovery-outcome"><Banner status="success" title="Done" announce>{text}</Banner></div>;
  }
  if (view.outcome === 'partial') {
    const r = view.result || {};
    const grants = r.status === 'grants_cleaned';
    return <div ref={focusRef} tabIndex={-1} className="hm-space-recovery-outcome" data-recovery-required={grants ? undefined : 'true'}>
      <Banner status="danger" announce onDismiss={onDismiss} dismissLabel="Dismiss deletion receipt"
        title={grants ? 'Access grants cleaned · the space was not deleted' : 'Deletion incomplete · recovery required'}>
        {view.message ? <p>{view.message}</p> : null}
        {grants ? <p>{`${count(r.access_grants_removed)} access grants removed.`}</p> : <>
          <p>{`Files deleted: ${count(r.files_deleted)} of ${count(r.files_total)}. Access grants pending: ${r.access_grants_pending ?? 'unknown'}.`}</p>
          {typeof r.recovery?.action === 'string' ? <p>{`Recovery action: ${r.recovery.action}`}</p> : null}
          {Object.hasOwn(r, 'marker_preserved') ? <p>{`Marker preserved: ${r.marker_preserved === null ? 'unknown' : String(r.marker_preserved)}`}</p> : null}
          {r.recovery && Object.hasOwn(r.recovery, 'retry_safe') ? <p>{`Recovery retry safe: ${r.recovery.retry_safe === null ? 'unknown' : String(r.recovery.retry_safe)}`}</p> : null}
          {String(r.recovery?.action || '').includes('recover_access_grants=True') ? <p>Grant recovery runs through MCP or the CLI only. This page never sends it and never retries.</p> : null}
          {Array.isArray(r.failed_keys) && r.failed_keys.length ? <ul className="hm-space-recovery-keys">{r.failed_keys.slice(0, 20).map(key => <li key={String(key)}><code>{String(key)}</code></li>)}</ul> : null}
        </>}
        <p>Nothing was retried and the page did not navigate away. Follow the recovery procedure before any new attempt.</p>
      </Banner>
    </div>;
  }
  const unknown = view.outcome === 'unknown';
  return <div ref={focusRef} tabIndex={-1} className="hm-space-recovery-outcome">
    <Banner status={unknown ? 'warning' : 'danger'} announce onDismiss={onDismiss} dismissLabel="Dismiss deletion receipt"
      title={unknown ? UNKNOWN_TITLES[kind] || 'Outcome unknown' : view.outcome === 'blocked' ? 'Not sent' : 'Refused by the server'}>{view.message}
      {kind === 'space' && view.result?.status === 'not_found' ? <p>If grant recovery is required, it runs through MCP or the CLI only. This page never sends it.</p> : null}</Banner>
  </div>;
}

/** Backups card and danger zone of the mounted Space. Presentation only; the server decides. */
export function SpaceRecovery({ snapshot, session, maintenance }) {
  const { identity } = snapshot;
  // Presentation floors of the existing pages; the server remains authoritative.
  const caller = session?.() || {};
  const section = snapshot.sections.recoveryBackups || { status: 'idle', data: null };
  const rows = section.data ? backupRows(section.data, identity.spaceId) : null;
  const browser = caller.auth_mode === 'browser';
  // #2915: a local deployment has no access grant; its server takes complete backups (#2914), the Portal has no control for them yet.
  const local = localCaller(caller);
  const reservesIds = browser || local;
  const info = snapshot.sections.metadata?.data;
  const personal = info?.kind === 'personal';
  const can = { create: canCreateBackup(caller, personal), manage: !personal && canManageBackup(caller), download: canDownload(caller) };
  const allowed = name => snapshot.actions[name]?.enabled === true;
  const [dialog, setDialog] = useState(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [typed, setTyped] = useState('');
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState(null);
  const [notice, setNotice] = useState(null);
  const [downloading, setDownloading] = useState(null);
  // #2118: the list of recovery points opens in a drawer; Details replaces the list there.
  const [listOpen, setListOpen] = useState(false);
  const [detail, setDetail] = useState(null);
  const opener = useRef(null), outcome = useRef(null), urls = useRef(new Set()), alive = useRef(true);
  const detailBody = useRef(null), detailButton = useRef(null), detailSource = useRef(null);

  useEffect(() => () => {
    alive.current = false;
    for (const url of urls.current) URL.revokeObjectURL(url);
    urls.current.clear();
  }, []);
  // A dialog or the list never survives a change of space, session or route epoch.
  useEffect(() => { if (dialog && !sameTarget(dialog.target, identity)) { setDialogOpen(false); setDialog(null); setView(null); setBusy(false); } }, [identity, dialog]);
  useEffect(() => { setListOpen(false); setDetail(null); }, [identity.spaceId, identity.sessionGeneration, identity.epoch]);
  useEffect(() => { if (view) outcome.current?.focus(); }, [view]);
  useLayoutEffect(() => {
    if (!listOpen || !detailSource.current) return;
    if (detail) detailBody.current?.focus();
    else {
      (detailButton.current || detailBody.current)?.focus();
      detailSource.current = null;
    }
  }, [detail, listOpen]);

  const open = (kind, row, event) => {
    if (busy) return;
    opener.current = event?.currentTarget || null;
    setTyped(''); setDescription(''); setView(null);
    setDialog({ kind, row: row || null, personal, target: bindTarget(identity, row) });
    setDialogOpen(true);
  };
  const close = () => {
    if (busy) return;
    // Preserve the dialog contents through the design system's exit transition.
    setDialogOpen(false);
    const back = opener.current;
    if (back?.isConnected) requestAnimationFrame(() => { if (back.isConnected && !back.disabled) back.focus(); });
  };
  async function submit() {
    if (!dialogOpen || busy || view) return;
    const kind = dialog.kind;
    // The row is re-read from the latest list; a vanished row is never sent.
    const row = dialog.target.backupId ? (rows || []).find(item => item.backup_id === dialog.target.backupId) || null : null;
    setBusy(true);
    const input = { target: dialog.target, row, ...(TYPED.has(kind) ? { confirmation: typed } : {}), ...(kind === 'create' ? { description, personal: dialog.personal } : {}) };
    const answer = await snapshot.act(ACTIONS[kind], input);
    if (!alive.current) return;
    setBusy(false);
    if (answer?.outcome === 'stale' || answer?.status === 'stale') { setDialogOpen(false); return; }
    const settled = answer?.outcome ? answer : answer?.status === 'unavailable'
      ? { outcome: 'blocked', message: 'This action is not available for this session. Nothing was sent.' }
      : { outcome: 'unknown', message: 'No answer was received. The operation may or may not have been applied. Refresh before trying again.' };
    // The action itself navigated away after a confirmed deletion.
    if (kind === 'space' && settled.outcome === 'confirmed') { setDialogOpen(false); return; }
    setView(settled);
    if (settled.outcome !== 'blocked') void snapshot.refresh().catch(() => {});
  }
  async function download(row) {
    if (downloading) return;
    setDownloading(row.backup_id); setNotice(null);
    const answer = await snapshot.act('recoveryDownload', { target: bindTarget(identity, row), row });
    if (!alive.current) return;
    setDownloading(null);
    if (answer?.outcome === 'confirmed' && answer.downloadStarted) {
      setNotice({ status:'information', title:'Download requested', text:'Check your browser’s downloads and keep the archive in a protected location.' });
    } else if (answer?.outcome === 'confirmed') {
      const url = URL.createObjectURL(answer.blob);
      urls.current.add(url);
      const link = Object.assign(document.createElement('a'), { href: url, download: answer.filename });
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => { URL.revokeObjectURL(url); urls.current.delete(url); }, 1000);
      setNotice({ status: 'success', title: 'Archive downloaded', text: 'Keep it in a protected location.' });
    } else if (answer?.outcome !== 'stale' && answer?.status !== 'stale') {
      setNotice({ status: 'danger', title: 'Download failed', text: answer?.message || 'The download is not available for this session. Nothing was saved.' });
    }
  }

  const kind = dialog?.kind;
  const personalDialog = dialog?.personal;
  const sharedState = kind === 'space' && MESH_LABELS.has(info?.hive_status_label);
  const typedOk = !TYPED.has(kind) || typed === identity.spaceId;
  const footer = view
    ? <DialogClose>Close</DialogClose>
    : <><DialogClose disabled={busy}>Cancel</DialogClose>
      <Button variant={kind === 'create' ? 'primary' : 'danger'} disabled={busy || !typedOk || !allowed(ACTIONS[kind])}
        onClick={() => { void submit(); }}>{busy ? 'Working…' : VERBS[kind]}</Button></>;
  const when = row => instant(row?.timestamp);
  // #2118 R1 (PD decision): the danger zone explains how a backup is restored; it sends nothing.
  const restoreShown = can.manage && !!rows?.length;
  const deleteShown = !personal && canDeleteSpace(caller) && (caller.auth_mode !== 'browser' || info?.can_delete === true);
  const latest = rows?.[0];
  const listTitle = detail ? 'Backup details' : `Backups of ${identity.spaceId}`;

  return <div className="hm-space-recovery" data-space-recovery={identity.spaceId}>
    <div data-settings-section="backups" tabIndex={-1}><Card headingLevel={2} title="Backups" description={personal
      ? 'Downloadable copies of your SHORT notes and MID Memory Bank.' : 'Manual recovery points for SHORT, MID and LONG.'}
      action={can.create ? <Button variant="secondary" size="sm" disabled={busy || !allowed('recoveryCreate')}
        onClick={event => open('create', null, event)}>Create backup</Button> : null}>
      {notice ? <Banner status={notice.status} title={notice.title} announce onDismiss={() => setNotice(null)} dismissLabel="Dismiss download message">{notice.text}</Banner> : null}
      {local ? <Banner status="information" title="Backups not in the Portal yet">The Portal can’t create, restore or download backups on a local deployment yet. Use the local backup calls described in the local mode documentation.</Banner>
        : ['idle', 'loading'].includes(section.status) && !rows ? <div role="status" className="hm-space-recovery-status"><Spinner /> Loading backups…</div>
        : section.status === 'unauthorized' ? <Banner status="warning" title="Backups unavailable">This session cannot list the backups of this space.</Banner>
          : !rows ? <Banner status="danger" title="Couldn't load backups">The list is unknown. Refresh before acting; no backup is assumed missing.</Banner>
            : <>
              {section.status === 'stale' ? <Banner status="warning" title="Showing the last known list">Refresh failed. States may be out of date.</Banner> : null}
              {section.status === 'partial' ? <Banner status="warning" title="Partial list">Some backups may be missing from this list.</Banner> : null}
              {personal && !rows.length ? <EmptyState title="No backup yet." /> : <div className="hm-space-recovery-summary">
                <p data-backup-summary="">{rows.length ? `${rows.length} ${rows.length === 1 ? 'backup' : 'backups'} · latest ${when(latest)}` : 'No backup yet.'}
                  {latest && !TERMINAL.has(latest.state) ? <span className="hm-space-recovery-muted"> · In progress, writes paused</span> : null}</p>
                {rows.length ? <Button variant="secondary" size="sm" aria-haspopup="dialog" onClick={() => { detailSource.current = null; setDetail(null); setListOpen(true); }}>View backups</Button> : null}
              </div>}
            </>}
    </Card></div>
    {maintenance}
    {restoreShown || deleteShown ? <section className="hm-space-recovery-danger" aria-labelledby={`hmRecoveryDanger-${identity.spaceId}`}>
      <h2 id={`hmRecoveryDanger-${identity.spaceId}`}>Danger zone</h2>
      {restoreShown ? <div className="hm-space-recovery-danger-row" data-danger-action="restore"><div><strong>Restore this space from a backup</strong>
        <p className="hm-space-recovery-muted">A backup is never restored over an existing space. {reservesIds
          ? 'Download a complete archive before deleting this space. Import it via Spaces › Create space › A complete archive on a deployment where its ID has never been used.'
          : 'Delete this space, then restore it with Spaces › Create space › A backup of a deleted space, or import a downloaded complete archive with Create space › A complete archive.'} Changes made since that backup are lost.</p></div>
      </div> : null}
      {deleteShown ? <div className="hm-space-recovery-danger-row" data-danger-action="space"><div><strong>Delete this space</strong>
        <p className="hm-space-recovery-muted">{local ? 'Removes SHORT, MID and LONG data.' : 'Removes SHORT, MID and LONG data and every access to it.'} The space ID stays reserved. Can't be undone.</p></div>
        <Button variant="danger" size="sm" disabled={busy || !allowed('recoverySpaceDelete')} onClick={event => open('space', null, event)}>Delete space</Button>
      </div> : null}
    </section> : null}
    <Drawer open={listOpen} onOpenChange={value => {
      // The confirmation owns dismissal while it covers the drawer.
      if (!value && !dialogOpen) setListOpen(false);
    }} title={listTitle} closeLabel="Close backups"
      footer={detail ? <><Button variant="secondary" onClick={() => setDetail(null)}>Back to backups</Button><DrawerClose>Close</DrawerClose></> : <DrawerClose>Close</DrawerClose>}>
      {detail ? <div tabIndex={-1} ref={detailBody}><BackupDetails detail={detail} browser={browser} /></div> : rows?.length ? <div className="hm-space-recovery-list" tabIndex={-1} ref={detailBody}>
        {notice ? <Banner status={notice.status} title={notice.title} announce onDismiss={() => setNotice(null)} dismissLabel="Dismiss download message">{notice.text}</Banner> : null}
        <Table aria-label={`Backups of ${identity.spaceId}`}><TableHeader><TableRow>
          <TableHead>Created</TableHead><TableHead>Description</TableHead><TableHead align="end">Size</TableHead>
          <TableHead align="end"><span className="hm-space-recovery-sr">Actions</span></TableHead>
        </TableRow></TableHeader><TableBody>{rows.map(row => <TableRow key={row.backup_id}>
          <TableCell><span className="hm-space-recovery-created">{when(row)}</span></TableCell>
          <TableCell><span className="hm-space-recovery-description">
            <span>{typeof row.description === 'string' && row.description.trim() ? row.description : '—'}</span>
            {row.kind === 'personal' ? <Badge>Personal copy</Badge> : <Lozenge status={LOZENGE[row.state] || 'information'} weight="medium">
              {STATE_LABELS[row.state] || 'State unavailable'}</Lozenge>}
          </span>{!TERMINAL.has(row.state) ? <span className="hm-space-recovery-muted">In progress · writes paused. Refresh to follow it.</span> : null}</TableCell>
          <TableCell align="end">{size(row.size ?? row.total_size)}</TableCell>
          <TableCell align="end"><span className="hm-space-recovery-actions">
            <Button variant="ghost" size="sm" aria-label={`Details of backup of ${when(row)}`}
              ref={row.backup_id === detailSource.current ? detailButton : undefined}
              onClick={() => { detailSource.current = row.backup_id; setDetail(row); }}>Details</Button>
            {can.download ? <Button variant="ghost" size="sm" aria-label={`Download backup of ${when(row)}`}
              disabled={!!downloading || !allowed('recoveryDownload') || browser && !row.browser_actions?.download || !DOWNLOADABLE.has(row.state)} onClick={() => { void download(row); }}>
              {downloading === row.backup_id ? 'Downloading…' : 'Download'}</Button> : null}
            {can.manage ? <Button variant="ghost" size="sm" aria-label={`Delete backup of ${when(row)}`}
              disabled={busy || !allowed('recoveryDelete') || browser && !row.browser_actions?.delete || !DELETABLE.has(row.state)} onClick={event => open('delete', row, event)}>Delete</Button> : null}
          </span></TableCell>
        </TableRow>)}</TableBody></Table>
      </div> : <div tabIndex={-1} ref={detailBody}><EmptyState title="No backup yet." /></div>}
    </Drawer>
    <Dialog open={dialogOpen} onOpenChange={value => { if (!value) close(); }} title={kind === 'create' && personalDialog ? 'Create a personal backup' : TITLES[kind] || ''} closeLabel="Close"
      description={kind === 'create' ? (personalDialog ? 'Copy SHORT notes and the MID Memory Bank into a downloadable archive.'
        : 'One verified archive with SHORT notes, the MID Memory Bank and LONG documents.')
        : kind === 'delete' ? `Permanently deletes the backup of ${when(dialog?.row)}. Space data stays in place.`
            : kind === 'space' ? (local ? `Permanently deletes ${identity.spaceId}: every note, Memory Bank file and LONG document.`
              : `Permanently deletes ${identity.spaceId}: every note, Memory Bank file, LONG document and access grant. Reusing the same ID never restores previous access.`) : undefined}
      footer={dialog ? footer : null}>
      {view ? <Outcome kind={kind} view={view} focusRef={outcome} /> : <div className="hm-space-recovery-form">
        {kind === 'create' ? <>{personalDialog
          ? <Banner title="SHORT and MID only">LONG documents are outside this copy. Changes made during the copy may appear in the archive.</Banner>
          : <Banner status="warning" title="Writes pause during capture">Reads continue. Temporary disk capacity is required for the complete archive. A failed or uncertain capture may require operator recovery before writes resume.</Banner>}
          <Field label="Description (optional)"><Input value={description} maxLength={personalDialog ? 500 : 1000} disabled={busy} onChange={event => setDescription(event.target.value)} /></Field></> : null}
        {sharedState ? <Banner status="danger" title="Shared-state deletion refused">This space carries shared Project Mesh state. The server refuses ordinary deletion; unsafe recovery is not available from this page.</Banner> : null}
        {kind === 'space' && !info ? <Banner status="warning" title="Space state unknown">The sharing state of this space could not be read. The server still applies every guard.</Banner> : null}
        {TYPED.has(kind) ? <Field label={`Type ${identity.spaceId} to confirm`}><Input value={typed} disabled={busy} autoComplete="off" spellCheck={false}
          onChange={event => setTyped(event.target.value)} /></Field> : null}
      </div>}
    </Dialog>
  </div>;
}

/**
 * Composition fragment for SV-SETTINGS / SV-SWITCH: lazy Settings reader,
 * guarded actions and the Settings slot. Integration merges it without
 * overriding names; no route, view or bootstrap is created.
 */
/** Receipt of a partial/unknown space deletion for this mount, outside the metadata gate. */
export function RecoveryReceipt({ snapshot, receipts }) {
  const receipt = useSyncExternalStore(receipts.subscribe, receipts.get);
  if (!receipt || !sameTarget(receipt.target, snapshot.identity)) return null;
  return <div className="hm-space-recovery-receipt" data-recovery-receipt={receipt.view.outcome}>
    <Outcome kind={receipt.kind} view={receipt.view} onDismiss={() => receipts.clear()} />
  </div>;
}

export function recoveryModule({ transfer, session, notify, navigate }) {
  const receipts = createReceiptStore();
  return Object.freeze({
    readers: recoveryReaders,
    actions: recoveryActions({ transfer, receipts, notify, navigate, session }),
    slots: Object.freeze({
      alerts: snapshot => <RecoveryReceipt snapshot={snapshot} receipts={receipts} />,
      settings: snapshot => <SpaceRecovery snapshot={snapshot} session={session} />,
    }),
  });
}
