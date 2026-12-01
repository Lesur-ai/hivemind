import React, { useEffect, useRef, useState } from 'react';
import { Badge, Banner, Button, Collapsible, Dialog, DialogClose, EmptyState, FilterBar, Input, Link, Lozenge, Progress,
  Spinner, Select, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, matchesFilters,
  LightningIcon, CheckCircleIcon, UserIcon } from '@lesur-ai/hivemind-ui';
import { activityPermission, canAct, createActivityActions } from './activity-actions.js';
import { FAMILIES, journalWindow, readActivity, readActivityMonitor, selectRecentActivity, selectActivityMonitor, date, text, validJournal } from './activity-data.js';
import { activityCriteria, INGEST_STATUSES } from './activity-route.js';
import { JobInspector } from '../ConsolidationView.jsx';
import { archiveIndexHold, archiveIndexReason, documentaryRead, indexingIssue } from './long/status-model.js';
import { IndexingDiagnostic } from './long/LongStatus.jsx';
import { Time } from './long/parts.jsx';
import './activity.css';

const labels = { running: 'Running', queued: 'Queued', succeeded: 'Succeeded', failed: 'Failed', cancelled: 'Cancelled',
  skipped: 'Skipped', changed_skipped: 'Changed · skipped', held: 'On hold', pending: 'Pending', paused: 'Paused', retry_wait: 'Waiting for retry', verification_pending: 'Verification pending', unknown: 'Unknown' };
const colors = { running: 'information', queued: 'warning', succeeded: 'success', failed: 'danger', cancelled: 'neutral', skipped: 'neutral', changed_skipped: 'neutral', held: 'warning', pending: 'warning', paused: 'warning', retry_wait: 'warning', verification_pending: 'warning', unknown: 'neutral' };
const acknowledged = status => ['queued', 'running', 'cancelled', 'cancelling', 'accepted', 'pending', 'already_running'].includes(status);
const retryReasons = { archive_disabled: 'MID archive transfer is disabled.', destination_unpinned: 'The worker has not pinned a LONG destination for this capture yet.',
  archive_reindex_required: 'Rebuild the Memory Vault index before retrying this capture.',
  capture_not_pending: 'This capture is no longer pending. Refresh its status.', identity_changed: 'The capture or pinned destination changed.', route_refused: 'Retry requires a DirectLocal space.',
  archive_unverified: 'A retained source does not match its size or SHA.', invalid_record: 'Retained capture metadata is invalid.', document_unverified: 'The recorded job or document could not be verified.', no_pending_files: 'All retained files are already acknowledged. Refresh the inventory.' };
const stamp = value => value ? new Date(value).toLocaleString('en-GB', { timeZone: 'UTC' }) + ' UTC' : 'Not reported';
const Status = ({ row }) => <Lozenge status={colors[row.status]}>{labels[row.status]}</Lozenge>;
function Flow({ row }) {
  return <span className="hm-activity-flow">{['indexing', 'capture'].includes(row.family) ? <><Badge color={row.scope === 'archive' ? 'purple' : 'gray'}>{row.scope === 'archive' ? 'Memory Vault · MID capture' : row.scope === 'primary' ? row.family === 'capture' ? 'Documents · legacy MID capture' : 'Documents' : 'Destination unknown · MID capture'}</Badge><span aria-hidden="true">→</span><Badge color="teal">LONG</Badge></>
    : row.family === 'consolidation' ? <><Badge color="blue">SHORT</Badge><span aria-hidden="true">→</span><Badge color="purple">MID</Badge></>
      : <Badge color="purple">MID</Badge>}</span>;
}
function ReportedProgress({ row, showStatus = true }) {
  return <span className="hm-activity-progress">{row.percent !== null ? <><Progress value={row.percent} label="Indexing progress" showValue={false} /><span>Progress: {row.percent}%</span></> : showStatus ? <Status row={row} /> : null}
    {Number.isSafeInteger(row.raw.queue_position) && row.raw.queue_position > 0 && row.active ? <span>{row.status === 'running' ? 'Active (position ' : 'Queue (position '}{row.raw.queue_position})</span> : null}
    {row.step ? <span className="hm-activity-muted">{row.step}</span> : null}</span>;
}
function Coverage({ data }) {
  return <div className="hm-activity-coverage">
    <p>Activity shows recent work. For preserved memory captures, open Memory → Long.</p>
    <Collapsible title="Available history and coverage">
      <p>Recent observations from the sources below. Coverage is limited, and missing records can have an unknown outcome.</p>
      {data?.coverage?.length ? <ul>{[...new Set(data.coverage.map(c => c.description).filter(Boolean))].map(value => <li key={value}>{value}</li>)}</ul> : null}
    </Collapsible>
    {data?.errors?.length ? <Banner status="warning" title="Partial activity history">{data.errors.join('. ')}. Missing observations do not establish an empty history.</Banner> : null}
  </div>;
}
function Journal({ row, receipt, snapshot }) {
  const [result, setResult] = useState(null), [busy, setBusy] = useState(false);
  const window = journalWindow(row);
  async function load(limit) {
    setBusy(true);
    const value = await snapshot.act('activityJournal', { row, receipt, limit });
    setResult(value); setBusy(false);
  }
  return <section className="hm-activity-journal" aria-label="Per-note consolidation journal">
    <h3>What happened to each note</h3>
    <p>Associated by the bounded operation time window, not by an exact job-to-batch correlation. Overlapping work may be included. Recording starts when journal history is enabled.</p>
    {window ? <>
      <p>{stamp(window.from)} – {stamp(window.to)}</p>
      <Button variant="secondary" size="sm" disabled={busy} onClick={() => { void load(20); }}>{busy ? 'Reading…' : 'Read journal'}</Button>
      {result?.status === 'ok' && Array.isArray(result.entries) ? <>
        <p>{result.entries.length} batches available in this response. {result.partial || result.has_more ? 'Limited or partial history; more records may exist.' : 'No further record reported in this bounded window.'} Earlier history can be unavailable.</p>
        {result.has_more || result.partial ? <Button size="sm" variant="secondary" disabled={busy} onClick={() => { void load(100); }}>Read up to 100 batches</Button> : null}
        {result.entries.map(entry => <details key={entry.consolidation_id}><summary>{stamp(entry.recorded_at)} · {entry.application_status || 'Unknown application'} · {entry.consolidation_id}</summary>
          {(entry.notes || []).map(note => <article key={note.id}><strong>{note.status === 'discarded' ? 'Discarded' : note.status === 'integrated' ? 'Attributed' : 'Unknown disposition'}{note.reason ? ` · ${note.reason}` : ''}</strong>
            <p>{note.agent || 'Actor not reported'} · {note.category || 'Category not reported'} · {stamp(note.noted_at)}</p><p className="hm-activity-source">{note.content}</p>
            <ul>{(entry.edits || []).filter(edit => edit.notes?.includes(note.id)).map((edit, index) => <li key={index}>{edit.file} · {edit.section || 'File'} · {edit.operation} · verification: {edit.verification || 'unknown'}</li>)}</ul>
          </article>)}
        </details>)}
      </> : result ? <Banner status="warning" title="Journal unavailable">Refresh Activity and reopen the operation before trying again.</Banner> : null}
    </> : <p>A complete started/finished time window is not reported. Journal association is unavailable.</p>}
  </section>;
}

function MonitorCriteria({ criteria, snapshot, ready }) {
  const [draft, setDraft] = useState(criteria);
  const criteriaKey = JSON.stringify(criteria);
  useEffect(() => { setDraft(criteria); }, [criteriaKey]);
  const change = (key, value) => setDraft(previous => ({ ...previous, [key]: value }));
  const apply = value => { if (!ready) return; void snapshot.select('activity', null, { ...value, offset: 0, pending_offset: 0, job: '', capture: '', focus: '' }).catch(() => {}); };
  return <form className="hm-activity-criteria" aria-label="Activity history criteria" onSubmit={event => { event.preventDefault(); apply(draft); }}>
    <label>Source<Select aria-label="Activity source" value={draft.source} options={[{ value: 'all', label: 'All sources' }, { value: 'documents', label: 'Documents' }, { value: 'vault', label: 'Memory Vault' }]} onValueChange={value => value && change('source', value)} /></label>
    <label>Work<Select aria-label="Activity family" value={draft.family} options={[{ value: 'all', label: 'All work' }, { value: 'pending', label: 'Pending files' }, ...Object.entries(FAMILIES).map(([value, label]) => ({ value, label }))]} onValueChange={value => value && change('family', value)} /></label>
    <label>History status<Select aria-label="History status" value={draft.status || 'all'} options={[{ value: 'all', label: 'Any status' }, ...INGEST_STATUSES.map(value => ({ value, label: labels[value] }))]} onValueChange={value => value && change('status', value === 'all' ? '' : value)} /></label>
    <label>Batch<Input aria-label="Ingestion batch" value={draft.batch_id} maxLength={256} onChange={event => change('batch_id', event.target.value)} /></label>
    <label>Source path on this page<Input aria-label="Ingestion source path" value={draft.source_path} maxLength={1024} onChange={event => change('source_path', event.target.value)} /></label>
    <Button type="submit" variant="secondary" size="sm" aria-disabled={!ready}>Apply criteria</Button><Button type="button" variant="ghost" size="sm" aria-disabled={!ready} onClick={() => apply(activityCriteria())}>Clear criteria</Button>
  </form>;
}
const vaultHref = spaceId => `#/spaces/${encodeURIComponent(spaceId)}/memory/long`;

function CaptureDetails({ row, spaceId, snapshot }) {
  const hold = row.raw.hold;
  const read = documentaryRead(snapshot);
  const policy = read.kind === 'ready' && !read.stale ? read.graph.mid_automation || {} : {};
  const issue = archiveIndexHold(hold) ? null : indexingIssue(row.raw, policy);
  const histories = { not_recorded: 'No job recorded', not_in_window: 'Job history outside the available window; outcome unknown', unavailable: 'Job history unavailable; outcome unknown', matched: 'Verified job observation' };
  return <section aria-label="Retained capture files"><h3>Retained MID capture</h3><p>{row.raw.pending_file_count} files await indexing in the entire capture. {row.raw.files.length} files are included on this page.</p>
    <p>Destination: {row.raw.archive === true ? 'Pinned Memory Vault' : row.raw.archive === false ? 'Legacy documentary LONG destination' : 'Not reported'}. Retry uses this capture’s server-pinned destination.</p>
    <p>Missing job history never establishes success. Capture retry includes every pending file, including files outside this page.</p>
    {issue ? <><Banner status={issue.tone} title={issue.title}><p>{issue.message}</p><p>{issue.state}</p>
      {issue.failedAttempts !== null ? <p>Failed attempts: {issue.failedAttempts.toLocaleString()}</p> : null}
      {issue.nextAttempt ? <p>Next indexing retry: <Time value={issue.nextAttempt} /></p> : null}</Banner><IndexingDiagnostic issue={issue} /></> : null}
    {archiveIndexHold(hold) ? <Banner status="warning" title="Memory Vault index needs rebuilding"
      actions={<Link href={vaultHref(spaceId)}>Open Memory Vault</Link>}>{archiveIndexReason(hold)} This capture remains pending.</Banner> : null}
    <ul>{row.raw.files.map((file, index) => <li key={`${file.bank_path}:${index}`}><strong>{file.bank_path || 'Filename not reported'}</strong><p>{labels[file.state] || 'State unknown'} · {histories[file.job_history] || 'History unknown'}</p><p>SHA-256: {file.sha256 || 'Not reported'}</p>{typeof file.progress_percent === 'number' ? <p>{file.progress_percent}% reported</p> : null}</li>)}</ul>
  </section>;
}
function Activity({ snapshot, caller, monitor = false }) {
  const criteriaFocus = useRef(false);
  const root = useRef(null), returnFocus = useRef(null), restoreFocus = useRef(false), inspectorWasOpen = useRef(false);
  const section = snapshot.sections.activity, data = section?.data;
  const [query, setQuery] = useState(''), [conditions, setConditions] = useState([]), [selected, setSelected] = useState(null);
  const [confirmation, setConfirmation] = useState(null), [feedback, setFeedback] = useState(null), [busy, setBusy] = useState(false);
  const [sort, setSort] = useState('newest');
  const criteria = monitor ? activityCriteria(snapshot.route.activity) : null;
  const matches = row => !criteria || (criteria.source === 'all' || ['indexing', 'capture'].includes(row.family) && row.scope === (criteria.source === 'vault' ? 'archive' : 'primary'))
    && (criteria.family === 'all' || row.family === criteria.family || criteria.family === 'pending' && (row.family === 'capture' || row.pendingDocument)) && (!criteria.status || row.status === criteria.status)
    && (!criteria.batch_id || row.family === 'indexing' && (criteria.family !== 'pending' || row.raw.batch_id === criteria.batch_id))
    && (!criteria.source_path || row.raw.source_path === criteria.source_path || row.family === 'capture' && row.raw.files.some(file => file.bank_path === criteria.source_path));
  const rows = data?.rows || [], filtered = rows.filter(matches), running = filtered.filter(row => row.active), done = filtered.filter(row => !row.active);
  const ready = ['ready', 'partial'].includes(section?.status) && !snapshot.busy;
  useEffect(() => {
    if (!criteriaFocus.current || section?.status === 'loading' || snapshot.busy) return;
    criteriaFocus.current = false;
    root.current?.querySelector('[aria-label="History status"]')?.focus();
  }, [section?.status, snapshot.busy]);
  const selectPage = patch => {
    if (!ready) return;
    void snapshot.select('activity', null, { ...criteria, ...patch, job: '', capture: '', focus: '' }).catch(() => {});
  };
  const unavailable = ['error', 'stale', 'unauthorized'].includes(section?.status) || !!data?.errors?.length;
  const noMatches = done.length > 0 || !filtered.length && !!(criteria?.status || criteria?.batch_id || criteria?.source_path);
  const fields = [
    { id: 'family', label: 'Operation', icon: LightningIcon, selection: 'multiple', options: Object.entries(FAMILIES).map(([value, label]) => ({ value, label })) },
    { id: 'status', label: 'Result', icon: CheckCircleIcon, selection: 'multiple', options: Object.entries(labels).map(([value, label]) => ({ value, label })) },
    { id: 'actor', label: 'Requested by', icon: UserIcon, selection: 'multiple', options: [...new Set(rows.map(row => row.actor).filter(Boolean))].sort().map(value => ({ value, label: value })) },
  ];
  const shown = done.filter(row => (!query.trim() || `${row.title} ${row.detail} ${row.actor || ''} ${row.id}`.toLowerCase().includes(query.trim().toLowerCase()))
    && matchesFilters(conditions, field => field === 'actor' ? row.actor ? [row.actor] : [] : [row[field]]));
  if (sort === 'oldest') shown.reverse();
  const focusCurrent = criteria && (criteria.job || criteria.capture) && ['job', 'capture', 'focus'].every(key => criteria[key] === data?.criteria?.[key]);
  const open = criteria ? focusCurrent && data?.selected?.status === 'ok' ? data.selected.row : null : rows.find(row => row.key === selected);
  const jobView = ['consolidation', 'compaction'].includes(open?.family)
    ? globalThis.PortalJobView?.jobView?.(open.raw) : null;
  const consolidationReceipt = open?.family === 'consolidation' && jobView?.consolidation;
  const facts = open ? [
    ['Job / capture', !consolidationReceipt ? open.id : null],
    ['Source', open.raw.source_path], ['Batch', open.raw.batch_id],
    ['Requested by', !consolidationReceipt ? open.actor : null],
    [open.status === 'running' ? 'Active position' : 'Queue position', !consolidationReceipt && Number.isSafeInteger(open.raw.queue_position) && open.raw.queue_position > 0 ? open.raw.queue_position : null],
    ['Entities created', Number.isSafeInteger(open.raw.created_entities) && open.raw.created_entities >= 0 ? open.raw.created_entities : null],
    ['Relations created', Number.isSafeInteger(open.raw.created_relations) && open.raw.created_relations >= 0 ? open.raw.created_relations : null],
    ...(!consolidationReceipt ? [
      ['Requested', date(open.raw.requested_at) || date(open.raw.created_at)], ['Queued', date(open.raw.queued_at)],
      ['Started', date(open.raw.started_at)], ['Updated', date(open.raw.updated_at)], ['Finished', date(open.raw.finished_at)],
    ] : []),
  ].filter(([, value]) => value !== undefined && value !== null) : [];
  const unknown = focusCurrent && data?.selected?.status === 'unknown';
  useEffect(() => {
    if (open || unknown) { inspectorWasOpen.current = true; return; }
    if (inspectorWasOpen.current) { inspectorWasOpen.current = false; restoreFocus.current = true; }
    if (!ready || open || unknown || !restoreFocus.current) return;
    restoreFocus.current = false;
    const row = [...(root.current?.querySelectorAll('[data-activity-key]') || [])].find(node => node.dataset.activityKey === returnFocus.current?.key);
    const target = returnFocus.current?.button ? row?.querySelector('button') : row;
    (target || root.current?.querySelector('input[type="search"]'))?.focus();
  }, [ready, open, unknown]);
  function openRow(row) {
    if (!ready) return;
    returnFocus.current = { key: row.key, button: document.activeElement?.tagName === 'BUTTON', criteria };
    if (!criteria) { setSelected(row.key); return; }
    const next = { ...criteria, job: row.family === 'capture' ? '' : row.id, capture: row.family === 'capture' ? row.id : '', focus: row.key };
    returnFocus.current.openRoute = JSON.stringify(next);
    void snapshot.select('activity', null, next).catch(() => {});
  }
  function closeInspector() {
    restoreFocus.current = true;
    if (!criteria) { setSelected(null); return; }
    const origin = returnFocus.current;
    const back = origin?.openRoute === JSON.stringify(criteria);
    void snapshot.select('activity', null, { ...(back ? origin.criteria : criteria), job: '', capture: '', focus: '' },
      { history: back ? 'back' : 'replace' }).catch(() => {});
  }
  const confirmed = confirmation?.receipt === data && ready ? confirmation : null;
  const queueGuarantee = data?.queue ? window.PortalJobView.guaranteeView(data.queue.guarantee, 'queue') : null;
  function rowActions(row, details = true) {
    return <span className="hm-activity-actions">{details ? <Button variant="ghost" size="sm" aria-label={`Details ${row.detail}`} aria-disabled={!ready} onClick={() => openRow(row)}>Details</Button> : null}
      {['cancel', 'retry', 'captureRetry'].filter(kind => canAct(caller(), row, kind, data?.graphObservation?.portal_actions)).map(kind => <Button key={kind} variant="ghost" size="sm" disabled={!ready || busy || kind === 'captureRetry' && (data?.pending?.automation?.archive_enabled !== true || archiveIndexHold(row.raw.hold))}
        onClick={() => setConfirmation({ row, kind, receipt: data })}>{kind === 'cancel' ? 'Cancel indexing…' : kind === 'captureRetry' ? 'Retry capture…' : 'Retry consolidation…'}</Button>)}
    </span>;
  }
  async function submit() {
    if (!confirmed || busy) return;
    setBusy(true);
    const result = await snapshot.act(confirmed.kind === 'cancel' ? 'activityCancel' : confirmed.kind === 'captureRetry' ? 'activityCaptureRetry' : 'activityRetry', confirmed);
    setFeedback({ result, row: confirmed.row }); setConfirmation(null); setBusy(false);
  }
  return <section ref={root} className="hm-activity" aria-label="Space activity">
    {criteria ? <MonitorCriteria criteria={criteria} snapshot={snapshot} ready={ready} /> : null}
    {criteria?.source === 'all' && ['all', 'consolidation', 'compaction'].includes(criteria.family) && data?.queue ? <section className="hm-activity-queue" aria-label="Space consolidation queue"><h2>Consolidation queue</h2><p>{data.queue.lane_state || 'State unknown'} · {Number.isSafeInteger(data.queue.queued_count) ? `${data.queue.queued_count} queued` : 'Queue count unknown'}. One job per Space runs at a time; queued work is FIFO.</p>
      <p>Queue guarantee: {queueGuarantee.label}. {queueGuarantee.help}</p>
      <details><summary>Queue facts and configuration</summary><pre className="hm-activity-source">{JSON.stringify(data.queue, null, 2)}</pre></details>
      {snapshot.actions.activityLaunch?.enabled ? <Button variant="secondary" size="sm" disabled={!ready} onClick={() => { void snapshot.act('activityLaunch', { receipt: data }); }}>Start a consolidation</Button> : null}</section> : null}
    {section?.status === 'loading' ? <div className="hm-activity-notice" role="status"><Spinner />Reading activity…</div> : null}
    {['error', 'stale', 'unauthorized'].includes(section?.status) ? <Banner status="warning" title={section.status === 'stale' ? 'Activity is stale' : 'Activity unavailable'}>Refresh to read current history. Row actions are unavailable.</Banner> : null}
    <div role="status" aria-label="Operation request outcome" className={feedback ? 'hm-activity-notice' : undefined}>{feedback ? <Banner status={acknowledged(feedback.result?.status) ? 'success' : 'warning'}
      title={acknowledged(feedback.result?.status) ? 'Request acknowledged' : 'Result not confirmed'}>
      {feedback.row.detail} · {feedback.result?.status || 'unknown'}. Refresh to check current work. This request is never automatically retried.
      {text(feedback.result?.message) ? <p>{feedback.result.message}</p> : null}
      {retryReasons[feedback.result?.reason] ? <p>{retryReasons[feedback.result.reason]}</p> : null}
    </Banner> : null}</div>
    {running.length ? <section className="hm-activity-running" aria-label="In progress"><h2>In progress · {running.length}</h2>
      {running.map(row => <div key={row.key} data-activity-key={row.key} className="hm-activity-running-row"><span><strong>{row.title}</strong><Flow row={row} /></span><span>{row.detail}</span><ReportedProgress row={row} />{rowActions(row)}</div>)}
    </section> : null}
    <div className="hm-activity-toolbar"><div className="hm-activity-search"><Input type="search" aria-label="Search activity" placeholder="Search activity…" value={query} onChange={event => setQuery(event.target.value)} /></div>
      <FilterBar aria-label="Filter activity" fields={fields} value={conditions} onValueChange={setConditions} /><span className="hm-activity-muted" role="status">{shown.length} of {done.length} recent operations</span></div>
    {shown.length ? <Table aria-label="Activity" surface="raised" stickyHeader><TableHeader><TableRow>
      <TableHead>Operation</TableHead><TableHead>Detail</TableHead><TableHead>Result</TableHead><TableHead><span className="hm-activity-hit"><Button variant="ghost" size="sm" onClick={() => setSort(sort === 'newest' ? 'oldest' : 'newest')}>Time {sort === 'newest' ? '↓' : '↑'}</Button></span></TableHead><TableHead>Requested by</TableHead><TableHead align="end">Actions</TableHead>
    </TableRow></TableHeader><TableBody>{shown.map(row => <TableRow key={row.key} data-activity-key={row.key} onActivate={ready ? () => openRow(row) : undefined}>
    <TableCell><strong>{row.title}</strong><Flow row={row} /></TableCell><TableCell>{row.detail}
      {archiveIndexHold(row.raw.hold) ? <p>Memory Vault index needs rebuilding. {archiveIndexReason(row.raw.hold)} <Link href={vaultHref(snapshot.identity.spaceId)}>Open Memory Vault</Link></p> : null}
    </TableCell><TableCell><Status row={row} /></TableCell><TableCell>{stamp(row.at)}</TableCell><TableCell>{row.actor || '—'}</TableCell><TableCell align="end">{rowActions(row)}</TableCell>
    </TableRow>)}</TableBody></Table> : section?.status !== 'loading' ? <EmptyState headingLevel={3} title={unavailable && !done.length ? 'Activity history unavailable' : noMatches ? 'No operation matches' : 'No recent operation reported'}
      description={unavailable && !done.length ? 'Refresh to read current history. Its current contents are unknown.' : noMatches ? 'Try other words or clear the filters and history criteria.' : 'No recent work is visible here. This does not mean your preserved memory is empty.'}
      actions={done.length ? <Button variant="secondary" size="sm" onClick={() => { setQuery(''); setConditions([]); }}>Clear search and filters</Button> : null} /> : null}
    {criteria ? <div className="hm-activity-pages" aria-label="Activity pages">
      {data?.history?.map(page => <nav key={page.scope} aria-label={`${page.scope === 'archive' ? 'Memory Vault' : 'Documents'} ingestion pages`}><p>{page.scope === 'archive' ? 'Memory Vault' : 'Documents'} · {page.count} jobs on this page · {page.total} in bounded history{page.partial ? ' · partial' : ''}</p>
        {page.count === 0 && page.offset > 0 ? <><p>This history page is empty; the available history may have changed.</p><Button size="sm" variant="secondary" aria-disabled={!ready} onClick={() => { if (ready) { criteriaFocus.current = true; selectPage({ offset: 0 }); } }}>Back to first job page</Button></> : null}
        <Button size="sm" variant="secondary" aria-disabled={!ready || !page.offset} onClick={() => { if (page.offset) selectPage({ offset: Math.max(0, page.offset - page.limit) }); }}>Previous jobs</Button>
        <Button size="sm" variant="secondary" aria-disabled={!ready || !page.next} onClick={() => { if (page.next) selectPage({ offset: page.offset + page.limit }); }}>Next jobs</Button>
        {page.warnings.map((warning, index) => <p key={index}>{warning}</p>)}</nav>)}
      {data?.pending ? <nav aria-label="Retained capture pages"><p>All retained capture destinations · {data.pending.partial ? 'Current totals unknown' : `${data.pending.capture_count} captures · ${data.pending.file_count} retained files`} · {data.pending.count} files on this page. Inventory totals combine destinations; row badges identify each source, and source filters do not change these totals.</p>
        <Button size="sm" variant="secondary" aria-disabled={!ready || !data.pending.offset} onClick={() => { if (data.pending.offset) selectPage({ pending_offset: Math.max(0, data.pending.offset - 25) }); }}>Previous files</Button>
        <Button size="sm" variant="secondary" aria-disabled={!ready || !data.pending.has_more} onClick={() => { if (data.pending.has_more) selectPage({ pending_offset: data.pending.offset + 25 }); }}>Next files</Button>
        {!data.pending.partial && data.pending.file_count === 0 ? <p>No retained MID files await indexing. This does not prove every current MID file is indexed.</p> : null}</nav> : null}
    </div> : null}
    {data?.pendingDocuments ? <section className="hm-activity-coverage" aria-label="Pending document versions"><p>{data.pendingDocuments.status === 'unknown' ? 'Pending document versions unavailable; current state is unknown.' : data.pendingDocuments.count ? `${data.pendingDocuments.count} pending document version${data.pendingDocuments.count === 1 ? '' : 's'} observed.` : 'No pending document version observed.'} Latest observation per path and SHA-256 from the newest 50 document jobs; this bounded window is not a global inventory.</p>
      <Button size="sm" variant="ghost" onClick={() => { void snapshot.select('activity', null, { source: 'documents', family: 'indexing' }); }}>All document jobs</Button></section> : null}
    <Coverage data={data} />
    {unknown ? <Dialog open title="Operation unknown" description={criteria.job || criteria.capture} onOpenChange={value => { if (!value) closeInspector(); }} footer={<DialogClose render={<Button variant="secondary" />}>Close</DialogClose>}><div className="hm-activity-dialog-body"><p>The requested record is unavailable in this bounded history or is not accessible. Its outcome remains unknown. Nothing will be replayed.</p></div></Dialog> : null}
    {open && !confirmed ? <Dialog open title={open.title} description={consolidationReceipt ? undefined : `${labels[open.status]} · ${open.detail}`} onOpenChange={value => { if (!value) closeInspector(); }}
      size="lg" footer={<DialogClose render={<Button variant="secondary" />}>Close</DialogClose>}>
      <div className="hm-activity-dialog-body">
      <Flow row={open} />
      {consolidationReceipt ? <div className="hm-consolidation-detail"><JobInspector designSystem view={jobView} /></div> : <ReportedProgress row={open} showStatus={false} />}
      {facts.length ? <dl className="hm-activity-facts">{facts.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{typeof value === 'number' ? value : text(value) || 'Not reported'}</dd></div>)}</dl> : null}
      {consolidationReceipt && jobView.tiles?.type !== 'tiles' && open.step ? <p className="hm-activity-muted">{open.step}</p> : null}
      {open.family !== 'capture' && !(consolidationReceipt && jobView.status === 'failed') && text(open.raw.error) ? <p>{open.raw.error}</p> : null}
      {open.family === 'capture' ? <CaptureDetails row={open} spaceId={snapshot.identity.spaceId} snapshot={snapshot} /> : null}
      {jobView && !consolidationReceipt ? <JobInspector designSystem view={jobView} /> : null}
      <div className="hm-activity-actions">{rowActions(open, false)}<Button variant="secondary" size="sm" aria-disabled={!ready} onClick={() => { if (ready) void snapshot.refresh({ section: 'activity' }).catch(() => {}); }}>Refresh operation</Button></div>
      {open.raw.ontology_diagnostics || open.raw.diagnostics ? <details><summary>Ontology diagnostics</summary><pre className="hm-activity-source">{JSON.stringify(open.raw.ontology_diagnostics || open.raw.diagnostics, null, 2)}</pre></details> : null}
      <details><summary>Reported operation details</summary><pre className="hm-activity-source">{JSON.stringify(open.raw, null, 2)}</pre></details>
      <p>{jobView ? 'This view shows a bounded observation of the job.'
        : open.family === 'capture' ? 'Retained captures are stored source versions. This bounded inventory reading does not establish ingestion completion.'
        : 'Best-effort, process-local observation. It is not durable audit history.'}</p>
      {open.family === 'consolidation' ? <Journal key={`${open.key}:${data.observedAt}`} row={open} receipt={data} snapshot={snapshot} /> : null}</div>
    </Dialog> : null}
    {confirmed ? <Dialog open title={confirmed.kind === 'cancel' ? 'Cancel indexing' : confirmed.kind === 'captureRetry' ? 'Retry retained capture' : 'Retry failed consolidation'} description={`Space ${snapshot.identity.spaceId} · ${confirmed.row.id}`}
      size="md" onOpenChange={value => { if (!value && !busy) setConfirmation(null); }} footer={<><DialogClose render={<Button variant="secondary" disabled={busy} />}>Keep current work</DialogClose>
        <Button variant="primary" disabled={busy} onClick={() => { void submit(); }}>{busy ? 'Requesting…' : 'Confirm request'}</Button></>}>
      <div className="hm-activity-dialog-body"><p>{confirmed.row.detail}</p><p>{confirmed.kind === 'cancel' ? 'Requests cooperative cancellation of this exact current document job. A running job stops cooperatively; this is not an immediate rollback guarantee.' : confirmed.kind === 'captureRetry' ? `Requests a new attempt for the entire capture: ${confirmed.row.raw.pending_file_count} pending files, including ${confirmed.row.raw.pending_file_count - confirmed.row.raw.files.length} outside this page. The existing worker performs the attempt; acknowledgement does not mean indexing succeeded. Resolve the cause first.` : 'Starts a new consolidation with the same recorded agent selection. It does not replay the old result.'}</p></div>
      {confirmed.kind === 'captureRetry' ? <ul>{confirmed.row.raw.files.map((file, index) => <li key={index}>{file.bank_path}</li>)}</ul> : null}
    </Dialog> : null}
  </section>;
}

/** Opt-in dormant composition; no product route is registered. */
export function activityComposition(options, caller) {
  const limit = options?.limit ?? 50;
  selectRecentActivity(null, limit);
  let latest = null, graphObservation = null;
  const guarded = createActivityActions({ identity: caller, latest: () => latest, captureRecovery: options?.captureRecovery });
  const read = async context => {
    const result = await (options?.monitor ? readActivityMonitor : readActivity)(context, { limit, graphObservation, previous: latest });
    graphObservation = result.graphObservation;
    latest = result;
    return result;
  };
  return { readers: { activity: { tab: 'activity', read, ...(options?.monitor ? { select: async (context, previous, options) => { const result = await selectActivityMonitor(context, previous, options); latest = result; return result; } } : {}) } },
    actions: { activityCancel: guarded.cancel, activityRetry: guarded.retry, activityCaptureRetry: guarded.captureRetry,
      activityLaunch: { allowed: identity => !!options?.launch && activityPermission(identity, 'write', 'mid_consolidate'),
        run: (context, { receipt } = {}) => {
          if (!context.isCurrent() || receipt !== latest || !receipt?.info || !options?.launch) return { status: 'stale' };
          options.launch(receipt.info, context); return { status: 'opened' };
        } }, activityJournal: { run: async (context, input = {}) => {
      const { row, receipt, limit: journalLimit } = input;
      if (receipt !== latest || !receipt?.rows.includes(row) || !context.isCurrent()) return { status: 'stale' };
      const window = journalWindow(row);
      if (!window || ![20, 100].includes(journalLimit)) return { status: 'unavailable' };
      const result = await context.call('journal_query', { ...window, limit: journalLimit });
      return validJournal(result, journalLimit) ? result : { status: 'unavailable' };
    } } },
    slots: { activity: snapshot => <Activity key={`${snapshot.identity.sessionGeneration}:${snapshot.identity.epoch}`} snapshot={snapshot} caller={caller} monitor={options?.monitor} /> },
  };
}
