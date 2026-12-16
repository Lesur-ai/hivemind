import React, { useEffect, useRef, useState } from 'react';
import { Banner, Button, Collapsible, Dialog, DialogClose, Link, Lozenge, Spinner } from '@lesur-ai/hivemind-ui';
import { Time } from './parts.jsx';
import { activityHash } from '../activity-route.js';
import { archiveIndexReason, captureStatus, countText, documentsStatus, vaultHref } from './status-model.js';
import { archiveReindexAvailable } from './job-actions.js';

const present = value => value !== null && value !== undefined && value !== '';

// Label / value rows of a diagnostics block. A missing value says so; it is never blank, zero or "healthy".
function Facts({ rows, label }) {
  return <dl className="hm-lstat-facts" aria-label={label}>{rows.map(([name, value, timestamp, mono]) => <div key={name}>
    <dt>{name}</dt>
    <dd>{!present(value) ? <span className="hm-lstat-muted">Not recorded</span>
      : timestamp ? <Time value={value} /> : mono ? <span className="hm-lstat-mono">{value}</span> : value}</dd>
  </div>)}</dl>;
}

export function IndexingDiagnostic({ issue }) {
  if (!issue.details.length) return null;
  return <Collapsible title="Indexing diagnostic"><Facts label="Indexing diagnostic" rows={issue.details.map(([name, value, timestamp]) => [name, value, timestamp, !timestamp])} /></Collapsible>;
}

function Unread({ kind, subject, snapshot }) {
  if (kind === 'loading') return <div className="hm-lstat-state" role="status"><Spinner label="Loading" /> Reading the {subject} status…</div>;
  if (kind === 'error') {
    return <Banner status="warning" title={`${subject} status unavailable`}
      actions={<Button variant="secondary" size="sm" onClick={() => { snapshot.refresh?.()?.catch?.(() => {}); }}>Refresh</Button>}>
      The status read did not answer. Nothing is shown as healthy or empty.
    </Banner>;
  }
  return null;
}

/**
 * The documentary (LONG) status beside the document catalogue (#1871): one compact line
 * of facts, the single Activity entry of the Documents destination and, on demand, the
 * configuration and projection details (#1946). It reads nothing: the Overview's status
 * read feeds it (status-model.js).
 */
export function DocumentsStatus({ snapshot }) {
  const [diagnostics, setDiagnostics] = useState(false);
  const status = documentsStatus(snapshot);
  if (status.kind === 'unauthorized') return null;
  if (status.kind !== 'ready') return <div className="hm-lstat" data-lstat="documents" data-lstat-state={status.kind}>
    <Unread kind={status.kind} subject="Documents" snapshot={snapshot} />
  </div>;
  const { connection } = status;
  return <section className="hm-lstat" data-lstat="documents" data-lstat-state="ready" aria-label="Documents status">
    <div className="hm-lstat-line">
      <Lozenge status={connection.tone}>{connection.label}</Lozenge>
      {status.watermark?.flagged ? <Lozenge status="warning">High-water mark preserved</Lozenge> : null}
      <span className="hm-lstat-muted" data-lstat-binding="">{status.binding}</span>
      {!status.counts ? <span className="hm-lstat-muted">Graph statistics unavailable</span> : null}
      <span className="hm-space-grow" />
      <span className="hm-lstat-tools">
        <Link href={activityHash(snapshot.identity.spaceId, { source: 'documents', family: 'indexing' })}>View indexing in Activity</Link>
        <Button variant="secondary" size="sm" aria-haspopup="dialog" onClick={() => setDiagnostics(true)}>Diagnostics</Button>
      </span>
    </div>
    {status.stale ? <Banner status="warning" title="Showing the last known LONG status">The latest read failed, so this status may be out of date.</Banner> : null}
    {status.partial ? <Banner status="warning" title="Partial LONG status">Some data may be unavailable, so these figures are lower bounds.</Banner> : null}
    {connection.banner ? <Banner status={connection.banner.status} title={connection.banner.title}>
      {connection.banner.copy}{connection.message ? <span className="hm-lstat-server">{connection.message}</span> : null}
    </Banner> : null}
    {/* #3511: the two indexes are rebuilt separately, and Reindex on this tab covers the documents only. */}
    {status.vaultHold ? <Banner status="warning" title="Memory Vault index needs rebuilding"
      actions={<Link href={vaultHref(snapshot.identity.spaceId)}>Open Memory Vault</Link>}>
      {archiveIndexReason(status.vaultHold)} Reindexing documents does not rebuild the Memory Vault index.
    </Banner> : null}
    <Dialog open={diagnostics} onOpenChange={setDiagnostics} size="lg" title="Documents diagnostics"
      description="Connection, configuration and projection details of this space's LONG documents." footer={<DialogClose>Close</DialogClose>}>
      <div className="hm-lstat hm-lstat-diagnostics" data-lstat="documents-diagnostics">
        <Facts label="Document graph inventory" rows={[
          ['Indexed documents', countText(status.counts?.documents)], ['Entities', countText(status.counts?.entities)], ['Relations', countText(status.counts?.relations)],
        ]} />
        <Facts label="Connection and configuration" rows={[['Binding', status.binding], ...status.explicit.map(([name, value]) => [name, value, false, true]),
          ]} />
        <p className="hm-lstat-note">The current extraction definition is shown under Document ontology.</p>
        <section aria-label="Entities by type">
          <h4 className="hm-lstat-heading">Entities by type</h4>
          {status.types === null ? <p className="hm-lstat-muted">Entity type distribution is not reported.</p>
            : status.types.length === 0 ? <p className="hm-lstat-muted">No entity type counts reported.</p>
              : <ul className="hm-lstat-types">{status.types.map(([name, value]) => <li key={name}><span>{name}</span><strong>{value}</strong></li>)}</ul>}
        </section>
        {status.watermark ? <section aria-label="Derived watermark">
          <h4 className="hm-lstat-heading">Derived watermark</h4>
          {status.watermark.flagged ? <Banner status="warning" title="High-water mark preserved">
            Push observed a bank_version regression (possible rollback/split-brain) — high-water mark preserved.</Banner> : null}
          <Facts label="Derived watermark" rows={status.watermark.rows} />
          <p className="hm-lstat-note">This watermark reports projection history only; it never decides mesh state.</p>
        </section> : null}
        {status.push.length ? <Facts label="Projection history" rows={status.push} /> : null}
      </div>
    </Dialog>
  </section>;
}

/**
 * Capture summary of the Memory Vault (#1871): what MID retains for LONG, what waits for
 * indexing and why it might be stuck. Distinct from the documentary status above.
 */
export function CaptureSummary({ snapshot, inventory, alerts = false }) {
  const capture = captureStatus(snapshot);
  // LONG tab (Product Designer, 2026-11-17): only capture problems show, as alerts above the archives. The backlog
  // figure is followed in Activity; the transfer settings and graph totals live elsewhere (Settings, the header).
  if (alerts) {
    if (!capture || (!capture.stale && !capture.issue)) return null;
    const { issue } = capture;
    return <div className="hm-lstat">
      {capture.stale ? <Banner status="warning" title="Showing the last known capture status">The latest read failed, so these figures may be out of date.</Banner> : null}
      {issue ? <Banner status={issue.tone} title={issue.title}>
        <span className="hm-lstat-server">{issue.message}</span>
        <span className="hm-lstat-server">{issue.state}</span>
        {issue.failedAttempts !== null ? <span className="hm-lstat-server">Failed attempts: {issue.failedAttempts.toLocaleString()}</span> : null}
        {issue.nextAttempt ? <span className="hm-lstat-server">Next indexing retry: <Time value={issue.nextAttempt} /></span> : null}
        {issue.capture ? <Link href={activityHash(snapshot.identity.spaceId, { family: 'capture', capture: issue.capture })}>View retry status</Link> : null}
      </Banner> : null}
    </div>;
  }
  const figures = inventory ? <Facts label="Memory Vault graph inventory" rows={[
    ['Indexed captures', countText(inventory.documents)], ['Entities', countText(inventory.entities)], ['Relations', countText(inventory.relations)],
  ]} /> : null;
  if (!capture) return figures ? <Collapsible title="Graph details"><div className="hm-lstat-diagnostics">{figures}</div></Collapsible> : null;
  const { issue } = capture;
  return <section className="hm-lstat hm-lstat-capture" data-lstat="capture" aria-label="Capture to the Memory Vault">
    <p className="hm-lstat-line"><span>Captures pending indexing</span><strong data-lstat-pending="">{capture.pending === null ? 'Unknown' : capture.pending.toLocaleString('en-GB')}</strong></p>
    {capture.stale ? <Banner status="warning" title="Showing the last known capture status">The latest read failed, so these figures may be out of date.</Banner> : null}
    {issue ? <Banner status={issue.tone} title={issue.title}>
      <span className="hm-lstat-server">{issue.message}</span>
      <span className="hm-lstat-server">{issue.state}</span>
      {issue.failedAttempts !== null ? <span className="hm-lstat-server">Failed attempts: {issue.failedAttempts.toLocaleString()}</span> : null}
      {issue.nextAttempt ? <span className="hm-lstat-server">Next indexing retry: <Time value={issue.nextAttempt} /></span> : null}
      {issue.capture ? <Link href={activityHash(snapshot.identity.spaceId, { family: 'capture', capture: issue.capture })}>View retry status</Link> : null}
    </Banner> : null}
    <Collapsible title="Capture details"><div className="hm-lstat-diagnostics">
    {figures}
    <dl className="hm-lstat-grid">
      {capture.pending !== 0 ? <div><dt>Oldest capture</dt><dd>{capture.oldest ? <Time value={capture.oldest} /> : <span className="hm-lstat-muted">Not recorded</span>}</dd></div> : null}
      <div><dt>Automatic transfer to LONG</dt><dd>{capture.transfer}</dd></div>
      <div><dt>Automatic compaction</dt><dd>{capture.compaction}</dd></div>
      {capture.threshold !== null ? <div><dt>Compaction target per file</dt><dd>{capture.threshold.toLocaleString()} bytes</dd></div> : null}
    </dl>
    <p className="hm-lstat-note">A zero backlog does not mean every current MID file is indexed.</p>
    {issue ? <IndexingDiagnostic issue={issue} /> : null}
    </div></Collapsible>
  </section>;
}

export function ArchiveReindex({ snapshot, section }) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [outcome, setOutcome] = useState(null);
  const data = snapshot.graphArchive ? section?.data : null;
  const collection = data?.embedding_collection;
  const needsRebuild = collection?.state === 'reindex_required';
  const canRebuild = section?.status === 'ready' && archiveReindexAvailable(data);
  const showOutcome = outcome && (outcome.status !== 'ok' || !needsRebuild || section?.status !== 'ready');
  const refresh = () => { void snapshot.refresh?.()?.catch?.(() => {}); };
  const region = useRef(null);
  // A rebuild removes or disables the button that opened the dialog: its outcome takes the focus.
  useEffect(() => { if (outcome) region.current?.focus({ preventScroll: true }); }, [outcome]);
  async function submit() {
    setBusy(true);
    let result;
    try { result = await snapshot.act('archiveReindex'); } catch { result = { status: 'unknown' }; }
    setOutcome(result); setBusy(false); setOpen(false); refresh();
  }
  if (!needsRebuild && !outcome) return null;
  return <div ref={region} tabIndex={-1} role="group" aria-label="Memory Vault index status" className="hm-lstat">
    {needsRebuild && !(showOutcome && outcome.status === 'ok') ? <Banner status="warning" title="Memory Vault index needs rebuilding"
      actions={canRebuild && outcome?.status !== 'unknown'
        ? <Button variant="secondary" size="sm" disabled={busy || snapshot.busy} onClick={() => setOpen(true)}>Rebuild Memory Vault index…</Button>
        : null}>
      {archiveIndexReason(collection)} Retained captures remain pending.
      {section?.status !== 'ready' ? ' Refresh the Vault to verify its current state.'
        : !canRebuild ? ' Ask a space manager to check the archive index.' : ''}
    </Banner> : null}
    {showOutcome ? <div role="status"><Banner status={outcome.status === 'ok' ? 'success' : 'warning'}
      title={outcome.status === 'ok' ? 'Memory Vault index ready' : outcome.status === 'failed' ? 'Rebuild did not complete' : outcome.status === 'refused' ? 'Rebuild unavailable' : 'Rebuild outcome unconfirmed'}
      actions={outcome.status !== 'ok' ? <Button variant="secondary" size="sm" onClick={refresh}>Refresh status</Button> : null}>
      {outcome.status === 'ok' ? 'The rebuilt index is active and verified. Follow pending captures in Activity.'
        : outcome.reason === 'namespace_busy' ? 'The Vault is busy. Refresh status before requesting another rebuild.'
          : outcome.status === 'unknown' ? 'Refresh status first. If the index still needs rebuilding after maintenance ends, reload this view before requesting another rebuild.'
          : 'Check the current Vault status before requesting another rebuild.'}
    </Banner></div> : null}
    <Dialog open={open} title="Rebuild Memory Vault index" description={`Space ${snapshot.identity.spaceId}`} size="md"
      onOpenChange={value => { if (!value && !busy) setOpen(false); }}
      footer={<><DialogClose render={<Button variant="secondary" disabled={busy} />}>Cancel</DialogClose>
        <Button variant="primary" disabled={!canRebuild || busy} onClick={() => { void submit(); }}>{busy ? 'Rebuilding…' : 'Rebuild index'}</Button></>}>
      <div className="hm-lstat-dialog"><p>Rebuild the search index for this space’s historical Memory Vault captures. Pending captures remain stored and are indexed separately.</p></div>
    </Dialog>
  </div>;
}

const SEND_RESULT = {
  queued: ['success', 'Request queued'], acknowledged: ['success', 'Request acknowledged'],
  partial: ['warning', 'Some files were not confirmed'], refused: ['danger', 'Request refused'],
  unavailable: ['warning', 'Request unavailable'], stale: ['warning', 'The view changed'], blocked: ['warning', 'Request already sent'],
};

/**
 * Manual "send the current bank files to LONG" (#1871). The retired Documents status page offered it whenever the
 * caller could write, whatever the automatic transfer said: it keeps that place beside the Memory Vault. It is the
 * shared Space action (`overviewSend`): its permission, receipt freshness and partial-result
 * guards are the action's own; an acknowledgement is never presented as completion.
 */
export function SendToLong({ snapshot }) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [result, setResult] = useState(null);
  const receipt = snapshot.sections.overviewAlerts?.data;
  const enabled = snapshot.actions?.overviewSend?.enabled === true;
  if (!enabled && !result) return null;
  const [tone, title] = result ? SEND_RESULT[result.status] || ['warning', 'Outcome needs checking'] : [];
  return <div className="hm-lstat-send" data-lstat="send">
    {enabled ? <Collapsible title="Manual transfer"><div className="hm-lstat-diagnostics"><Button variant="secondary" size="sm" disabled={!receipt?.info || snapshot.busy} onClick={() => setOpen(true)}>Send MID files to LONG…</Button></div></Collapsible> : null}
    {result ? <div role="status"><Banner status={tone} title={title}>
      {result.status}. Requests are not automatically retried; acknowledgement does not mean processing succeeded.
      {result.errors ? <span className="hm-lstat-server">{result.errors} processing errors reported.</span> : null}
    </Banner></div> : null}
    <Dialog open={open} title="Send bank to LONG" description={`Space ${snapshot.identity.spaceId}`} size="md"
      onOpenChange={value => { if (!value && !busy) setOpen(false); }}
      footer={<><DialogClose render={<Button variant="secondary" disabled={busy} />}>Cancel</DialogClose>
        <Button variant="primary" disabled={busy} onClick={async () => {
          setBusy(true);
          let answer;
          try { answer = await snapshot.act('overviewSend', { receipt }); } catch { answer = { status: 'unknown' }; }
          setResult(answer); setOpen(false); setBusy(false);
        }}>Confirm request</Button></>}>
      <div className="hm-lstat-dialog"><p>Project the current non-volatile bank files to LONG using the existing action. Automatic transfer remains unchanged.</p></div>
    </Dialog>
  </div>;
}
