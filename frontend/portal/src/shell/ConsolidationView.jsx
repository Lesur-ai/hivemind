import React, { createContext, useContext, useLayoutEffect, useRef } from 'react';
import {
  Avatar, Badge, Banner, Button, Card, CopyIcon, Dialog, DialogClose, Drawer, DrawerClose, EmptyState, Field, Icon,
  Link, Lozenge, NumberField, Progress, Spinner, Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';

// Consolidation presentation of the React document (#1198): the per-note tiles
// and the job inspector body, shared by the Consolidation screen (below) and
// the Dashboard. The Consolidation and Dashboard views keep every
// derivation (selection pins, lot states, result rows, permissions, reads,
// refresh) and hand over a display-ready view-model; these components only
// draw it. Class names are the legacy hooks of the existing oracles and of the
// legacy palette the island keeps. All text is rendered as text.

const text = value => (value === undefined || value === null ? '' : String(value));
const DesignSystem = createContext(false);
const LOZENGE = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };

// Verbatim server text, as text, with the legacy hooks.
function ServerMessage({ message }) {
  const ds = useContext(DesignSystem);
  if (!message) return null;
  if (ds) return <Banner title="Server message">{text(message)}</Banner>;
  return <div className="server-msg">
    <span className="server-msg-label">Server message</span>
    <span className="server-msg-text" lang="en">{text(message)}</span>
  </div>;
}

function Timestamp({ iso }) {
  const t = window.fmtTimestamp(iso);
  if (!t.text) return <span className="text-faint">—</span>;
  return <span className="mono-data" title={t.title}>{t.text}{t.zone ? <>{' '}<span className="unit-timezone">{t.zone}</span></> : null}</span>;
}

function ReceiptTime({ iso }) {
  if (!iso) return '—';
  const t = window.fmtTimestamp(iso, { readable: true });
  return <time dateTime={iso} title={t.title}>{t.text}</time>;
}

function Copyable({ value }) {
  const full = text(value);
  return <span className="mono-chip">
    <span className="mono-chip-value">{full}</span>
    <button type="button" className="copy-btn" data-action="copy-value" data-value={JSON.stringify(full)} aria-label={`Copy ${full}`}>
      <Icon icon={CopyIcon} />
    </button>
  </span>;
}

// The design-system catalog has no alert glyph: same drawing as the legacy one.
function AlertGlyph() {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 4 3.5 19.5h17z" /><path d="M12 10.5v4M12 17.3v.1" />
  </svg>;
}

function Unavailable({ message }) {
  if (useContext(DesignSystem)) return <Banner title="Not available">{message}</Banner>;
  return <div className="state state-unavailable"><span className="micro-label">Not available</span><p>{message}</p></div>;
}

function Bar({ view }) {
  const meta = [view.phase, view.label].filter(Boolean).join(' · ');
  return <div className="consol-progress">
    <Progress label={`Progress as of last refresh: ${view.label || view.phase || 'in progress'}`}
      value={Number.isFinite(view.pct) ? view.pct : null} min={0} max={100} />
    <div className="consol-progress-meta body-small">{meta}<span className="consol-asof"> · as of last refresh</span></div>
  </div>;
}

// One tile per selected note, in drawing order. Tiles are anonymous ordinals,
// not interactive targets, and the grid is one labelled image.
export function ConsolidationTiles({ view }) {
  if (!view || typeof view !== 'object') return null;
  if (view.type === 'bar') return <Bar view={view} />;
  if (view.type === 'unavailable') {
    return <div className="consol-tiles consol-tiles-unavailable body-small">
      {`${text(view.text)}${view.counters ? ` ${view.counters}` : ''}`}
      {view.sources ? <p className="consol-sources body-small">{view.sources}</p> : null}
    </div>;
  }
  if (view.type !== 'tiles' || !Array.isArray(view.runs) || !Array.isArray(view.legend)) return null;
  const labels = Object.fromEntries(view.legend);
  let ordinal = 0;
  const tiles = view.runs.flatMap(([state, count]) => Array.from({ length: count }, () => {
    ordinal += 1;
    return <span key={ordinal} className={`consol-tile consol-tile-${state}`}
      title={`Note ${ordinal} · ${state === 'pending' ? view.pendingLabel : labels[state] || state}`} />;
  }));
  return <div className="consol-tiles">
    <div className="consol-tiles-counters body-small">
      <span><span className="mono-data">{`${text(view.done)}/${text(view.total)}`}</span> notes processed</span>
      <span>{text(view.lotLabel)}</span>
      <span className="consol-asof">as of last refresh</span>
    </div>
    <div className="consol-tile-grid" role="img" aria-label={`Per-note progress as of last refresh: ${text(view.summary)}.`}>{tiles}</div>
    <ul className="consol-tile-legend body-small" aria-label="Legend">
      {view.legend.map(([state, label]) => <li key={state}><span className={`consol-tile consol-tile-${state}`} aria-hidden="true" />{label}</li>)}
    </ul>
    {view.sources ? <p className="consol-sources body-small">{view.sources}</p> : null}
  </div>;
}

function Metrics({ result }) {
  if (!result) return null;
  if (result.nothing) {
    return <div className="consol-nothing"><span className="micro-label">Nothing to do</span><ServerMessage message={result.nothing} /></div>;
  }
  return <>
    <div className="table-scroll">
      <Table density="compact">
        <TableBody>
          {result.rows.map(([label, value]) => <TableRow key={label}>
            <TableHead scope="row">{label}</TableHead>
            <TableCell align="end"><span className="mono">{value}</span></TableCell>
          </TableRow>)}
        </TableBody>
      </Table>
    </div>
    {result.partial ? <p className="consol-partial body-small">{result.partial}</p> : null}
  </>;
}

// #3101: the closed stop cause of a job (label from the view model, exact code beside it).
function StopCause({ cause, className = 'consol-stop-cause body-small' }) {
  if (!cause) return null;
  return <p className={className}>Stop cause: {cause.label !== cause.code ? <>{cause.label} </> : null}<code>{cause.code}</code></p>;
}

function Advisory({ items }) {
  if (!items.length) return null;
  return <div className="consol-size-advisory">
    <Lozenge status="warning">Files above the threshold before consolidation</Lozenge>
    <p className="body-small">Check the automatic compaction result for the subsequent maintenance outcome.</p>
    <div className="table-scroll">
      <Table density="compact">
        <TableHeader><TableRow>
          <TableHead scope="col">File</TableHead>
          <TableHead scope="col" align="end">UTF-8 bytes</TableHead>
          <TableHead scope="col" align="end">Advisory threshold</TableHead>
        </TableRow></TableHeader>
        <TableBody>
          {items.map(item => <TableRow key={item.filename}>
            <TableCell><span className="mono-data">{item.filename}</span></TableCell>
            <TableCell align="end"><span className="mono-data">{item.utf8_bytes}</span></TableCell>
            <TableCell align="end"><span className="mono-data">{item.max_size}</span></TableCell>
          </TableRow>)}
        </TableBody>
      </Table>
    </div>
  </div>;
}

const AUTO_LABELS = {
  ok: 'Files compacted', not_needed: 'No oversized files', disabled: 'Disabled by configuration',
  not_applicable: 'Space not eligible', error: 'Compaction failed', partial: 'Compaction incomplete',
  cancelled: 'Compaction interrupted',
};

function AutoCompaction({ auto }) {
  const ds = useContext(DesignSystem);
  if (!auto) return null;
  const failed = ['error', 'partial', 'cancelled'].includes(auto.status) || auto.recovery_required;
  const Wrapper = ds ? Banner : 'section';
  return <Wrapper {...(ds ? { status:failed ? 'warning' : 'information', title:`Automatic MID compaction — ${AUTO_LABELS[auto.status] || 'Unknown outcome'}` } : {className:`state ${failed ? 'state-error' : ''}`,role:failed ? 'alert' : 'status'})}>
    <div>
      {!ds ? <h4>{`Automatic MID compaction — ${AUTO_LABELS[auto.status] || 'Unknown outcome'}`}</h4> : null}
      {auto.started_at ? <div>Started: <Timestamp iso={auto.started_at} /></div> : null}
      {auto.finished_at ? <div>Finished: <Timestamp iso={auto.finished_at} /></div> : null}
      {auto.reason ? <p>{auto.reason}</p> : null}
      {auto.recovery_required ? <p>Recovery must be checked before retrying.</p> : null}
      {auto.preimage_id ? <p>{`Retained source: ${auto.preimage_id}`}</p> : null}
      {auto.files.length
        ? <ul>{auto.files.map(file => <li key={file.filename}>{file.filename}{file.error ? ` — ${file.error}` : ''}</li>)}</ul> : null}
      {auto.preimage_id ? <p className="body-small">Originals are retained before compaction. LONG indexing has its own status.</p> : null}
    </div>
  </Wrapper>;
}

function MetaRow({ label, children }) {
  return <div className="consol-jobmeta-row"><span className="micro-label">{label}</span>{children}</div>;
}

const RECEIPT_STATES = {
  queued: ['neutral', 'Queued'], running: ['warn', 'Running'],
  succeeded: ['ok', 'Completed'], failed: ['error', 'Failed'],
};

function ReceiptAuthors({ view, avatars = false }) {
  if (!view.authors?.length) return <p className="hm-consol-receipt-fallback">{view.authors ? 'No notes' : view.authors_fallback}</p>;
  return <ul className="hm-consol-receipt-authors" role="list" aria-label={view.authors_title}>
    {view.authors.map(({ kind, name, avatar }, index) => <li key={index}>
      {avatars && (kind === 'agent' || kind === 'user' || kind === 'other_agent')
        ? <Avatar size="sm" name={avatar || name} decorative /> : null}
      <span>{name}</span>
    </li>)}
  </ul>;
}

function Guarantee({ value }) {
  return <span title={value.code || undefined}><Badge>{value.label}</Badge>
    {value.unrecognizedCode ? <> <code>{value.unrecognizedCode}</code></> : null}{' '}{value.help}</span>;
}

function ReceiptSummary({ view, position }) {
  const state = view.status === 'succeeded' && view.result?.partial
    ? ['warn', 'Partial completion'] : position || RECEIPT_STATES[view.status] || ['neutral', 'Unknown'];
  return <div className="hm-consol-receipt-summary">
    <div className="hm-consol-receipt-heading">
      <h3 className="body-small">{view.authors_title}</h3>
      <Lozenge status={LOZENGE[state[0]]}>{state[1]}</Lozenge>
    </div>
    <ReceiptAuthors view={view} avatars />
    <dl className="hm-consol-receipt-attribution">
      {view.requested_by ? <><dt>Requested by</dt><dd>{view.requested_by}</dd></> : null}
      {view.stamps.map(([label, iso]) => <React.Fragment key={label}>
        <dt>{label}</dt><dd><ReceiptTime iso={iso} /></dd>
      </React.Fragment>)}
      <dt>Guarantee</dt><dd><Guarantee value={view.guarantee} /></dd>
    </dl>
  </div>;
}

export function jobDrawerTitle(space) {
  return space ? `Consolidation in ${space}` : 'Consolidation';
}

// The shared job body. Its parent owns the dialog, freshness and refresh action.
export function JobInspector({ designSystem = false, ...props }) {
  return <DesignSystem.Provider value={designSystem}><Inspector {...props} /></DesignSystem.Provider>;
}
function Inspector({ view, CopyComponent }) {
  const ds = useContext(DesignSystem);
  const CopyValue = CopyComponent || (ds ? Copy : Copyable);
  if (!view || typeof view !== 'object') return null;
  if (view.empty && ds) return <Banner title="No job payload">No job details were returned.</Banner>;
  if (view.empty) return <div className="mono-block">No job payload.</div>;
  if (view.notFound) {
    return <div className="consol-job-notfound">
      <Unavailable message="The job status could not be confirmed." />
      <p>Status code: <code>{view.status}</code></p>
      <ServerMessage message={view.message} />
    </div>;
  }
  const position = view.queue_position === 1 ? ['warn', 'Running']
    : view.queue_position >= 2 ? ['warn', `Position ${view.queue_position} in queue`] : null;
  const result = <>
    <Metrics result={view.result} />
    <Advisory items={view.advisory} />
    <AutoCompaction auto={view.auto} />
  </>;
  let outcome = null;
  if (view.status === 'succeeded') outcome = <><StopCause cause={view.cause} />{result}</>;
  else if (view.status === 'failed') {
    outcome = <>
      {ds ? <Banner status="danger" title="Failed">{text(view.error)}</Banner> : <div className="state state-error" role="alert"><AlertGlyph /><div>
        <div className="micro-label">Failed</div><ServerMessage message={view.error} />
      </div></div>}
      <StopCause cause={view.cause} />
      {result}
    </>;
  } else if (view.message) outcome = <><StopCause cause={view.cause} /><ServerMessage message={view.message} /></>;
  else outcome = <StopCause cause={view.cause} />;
  const compactReceipt = ds && view.consolidation;
  const identifiers = <>
    {view.space_id ? <MetaRow label="Space"><CopyValue value={view.space_id} /></MetaRow> : null}
    {view.job_id ? <MetaRow label="Job ID"><CopyValue value={view.job_id} /></MetaRow> : null}
  </>;
  const meta = compactReceipt ? null : <div className="consol-jobmeta">
    {identifiers}
    {view.consolidation
      ? <MetaRow label={view.authors_title}><ReceiptAuthors view={view} /></MetaRow>
      : <MetaRow label={view.scope_title}><span className="consol-scope-label">{view.scope_label}</span></MetaRow>}
    {view.requested_by ? <MetaRow label="Requested by"><span className="mono-data">{view.requested_by}</span></MetaRow> : null}
    <MetaRow label="Guarantee"><Guarantee value={view.guarantee} /></MetaRow>
    {view.stamps.map(([label, iso]) => <MetaRow key={label} label={label}><Timestamp iso={iso} /></MetaRow>)}
    {position ? <div className="consol-jobmeta-row"><Lozenge status={LOZENGE[position[0]]}>{position[1]}</Lozenge></div> : null}
  </div>;
  return <div className="consol-jobinspect">
    {compactReceipt ? <>
      {view.space_id || view.job_id ? <div className="hm-consol-receipt-identifiers">{identifiers}</div> : null}
      <ReceiptSummary view={view} position={position} />
    </> : null}
    {view.automaticTrigger ? ds ? <Banner status="information" title="Automatic consolidation">{view.automaticTrigger}</Banner> : <p role="status">{view.automaticTrigger}</p> : null}
    <ConsolidationTiles view={view.tiles} />
    {meta}
    {outcome}
  </div>;
}

// The Consolidation screen of the React document (#1198): global, scoped and
// the Space consolidation section. The Consolidation view publishes a copied
// snapshot; every read, guard, permission, derivation and action stays there.
// Buttons keep the shell's [data-action] delegate, so this view only draws.
// All server text is rendered as text.
const STATUS = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };
const spaceHref = id => `#/spaces/${encodeURIComponent(id)}`;

// Instants read as body text, like the Dashboard; the title keeps the full value.
function When({ iso }) {
  const t = window.fmtTimestamp(iso);
  return t.text ? <time dateTime={iso} title={t.title}>{t.zone ? `${t.text} ${t.zone}` : t.text}</time> : '—';
}
function Action({ action, children, variant = 'secondary', ...props }) {
  return <Button variant={variant} data-action={action} {...props}>{children}</Button>;
}
function Loading({ children }) {
  return <div className="hm-consolidation-loading" role="status"><Spinner label="Loading" />{children}</div>;
}
function Copy({ value }) {
  return <span className="hm-consolidation-copy"><span>{text(value)}</span>
    <Action action="copy-value" variant="ghost" data-value={JSON.stringify(text(value))} aria-label={`Copy ${text(value)}`}>Copy</Action></span>;
}

function Denied({ denied }) {
  if (!denied?.length) return null;
  return <Banner status="warning" title={`${denied.length} space(s) not accessible`} className="hm-consolidation-denied">
    <ul className="hm-consolidation-list">{denied.map((item, index) => <li key={`${item.space_id}:${index}`}>
      <Copy value={item.space_id} />{item.message ? <p>{item.message}</p> : null}
    </li>)}</ul>
  </Banner>;
}

function JobRow({ row }) {
  return <article className="consol-job-row" data-job-id={row.job_id || undefined}>
    <div className="consol-job-heading">
      <Link className="hm-consolidation-space" href={spaceHref(row.space_id)}>{row.space_id}</Link>
      <Lozenge status={STATUS[row.severity] || 'neutral'}>{row.status}</Lozenge>
      {row.job_id ? <Action action="consol-job" data-job-id={row.job_id} aria-label={`Inspect job ${row.job_id}`}>Details</Action> : null}
    </div>
    <p className="consol-job-meta">
      <span>{row.scope_label}{row.position !== null ? ` · Position ${row.position}` : ''}</span>
      <span>{row.at ? <When iso={row.at} /> : row.atFallback}</span>
      {row.requested_by ? <span>Requested by {row.requested_by}</span> : null}
    </p>
    {row.tiles ? <ConsolidationTiles view={row.tiles} /> : null}
    {row.partial ? <Lozenge status="warning" className="hm-consolidation-partial">Partial completion</Lozenge> : null}
    {row.error ? <Banner status={row.status === 'Failed' ? 'danger' : 'information'} title="Server message">{row.error}</Banner> : null}
    <StopCause cause={row.cause} className="hm-consolidation-muted consol-stop-cause" />
    {row.code ? <p className="hm-consolidation-muted">Status code: <code>{row.code}</code></p> : null}
  </article>;
}

function Section({ title, rows, empty, hint }) {
  return <Card headingLevel={2} title={title} action={<Badge>{String(rows.length)}</Badge>} className="hm-consolidation-section">
    <div className="consol-job-list">{rows.length ? rows.map((row, index) => <JobRow key={`${row.space_id}/${row.job_id || index}`} row={row} />)
      : <EmptyState headingLevel={3} title={empty} description={hint} />}</div>
  </Card>;
}

function Lanes({ s }) {
  const lanes = s.lanes;
  if (!lanes) {
    if (s.lanesError?.unavailable) return <Banner title="Not available">{s.lanesError.message}</Banner>;
    if (s.lanesError) {
      return <Banner status="danger" title="Couldn't load consolidation jobs" actions={<Action action="consol-refresh">Retry</Action>}>{s.lanesError.message}</Banner>;
    }
    // Like the legacy view: without data the reason replaces the loader.
    return s.unavailable ? <Banner title="Not available">{s.unavailable}</Banner> : <Loading>Loading consolidation jobs…</Loading>;
  }
  if (lanes.state === 'denied') return <><Banner title="Not available">Consolidation data is not accessible.</Banner><Denied denied={lanes.denied} /></>;
  if (lanes.state === 'empty') return <EmptyState headingLevel={2} title="No spaces visible" description="This token cannot see any consolidation lanes." />;
  return <>
    <Section title="In progress" rows={lanes.active} empty="No jobs in progress" hint="Refresh to check for newly submitted jobs." />
    {lanes.diagnostics.length ? <Banner status="warning" title="Lane details unavailable">
      {lanes.diagnostics.map((line, index) => <p key={index}>{line}</p>)}</Banner> : null}
    <Section title="Recent history" rows={lanes.history} empty="No completed jobs available" hint={lanes.historyHint} />
    <p className="hm-consolidation-note hm-consolidation-muted">{lanes.historyNote}</p>
    {lanes.unreported.length ? <Card headingLevel={2} title="Unknown state" className="hm-consolidation-section">
      <Banner status="warning">Some jobs have an unknown state.</Banner>
      <div className="consol-job-list">{lanes.unreported.map((row, index) => <JobRow key={`${row.space_id}/${row.job_id || index}`} row={row} />)}</div>
    </Card> : null}
    <Denied denied={lanes.denied} />
  </>;
}

function StaleResults({ scan }) {
  if (scan.phase === 'loading') return <Loading>Scanning stale banks…</Loading>;
  if (scan.phase === 'unavailable') return <Banner title="Not available">{scan.message}</Banner>;
  if (scan.phase === 'error') {
    return <Banner status="danger" title={scan.title} actions={<Action action="consol-stale-scan">Retry</Action>}>{scan.message}</Banner>;
  }
  if (scan.phase !== 'ok') return null;
  const line = `Scanned ${scan.scanned} accessible space(s)${scan.scoped ? '; showing this space only' : ''} at thresholds ≥ ${scan.minNotes} notes, ≥ ${scan.minAgeDays} days.`;
  return <>
    <p className="hm-consolidation-scan hm-consolidation-muted">{line}</p>
    {scan.rows.length ? <>
      <div className="hm-consolidation-heading-row">
        <h3>{`${scan.rows.length} matching space(s)`}</h3>
        <Action action="consol-stale-all">Consolidate all stale</Action>
      </div>
      <div className="hm-consolidation-table">
        <Table density="compact">
          <TableHeader><TableRow>
            <TableHead scope="col">Space</TableHead><TableHead scope="col" align="end">Notes</TableHead>
            <TableHead scope="col" align="end">Oldest (days)</TableHead><TableHead scope="col">Oldest note</TableHead>
            <TableHead scope="col">Actions</TableHead>
          </TableRow></TableHeader>
          <TableBody>{scan.rows.map(row => <TableRow key={row.space_id}>
            <TableCell><Link href={spaceHref(row.space_id)}>{row.space_id}</Link></TableCell>
            <TableCell align="end"><span className="mono-data">{row.notes}</span></TableCell>
            <TableCell align="end"><span className="mono-data">{row.age}</span></TableCell>
            <TableCell>{row.oldest ? <When iso={row.oldest} /> : '—'}</TableCell>
            <TableCell><Action action="consol-stale-row" data-space={row.space_id} aria-label={`Consolidate ${row.space_id}`}>Consolidate</Action></TableCell>
          </TableRow>)}</TableBody>
        </Table>
      </div>
    </> : <EmptyState headingLevel={3} title="No stale banks" description={`No stale banks at the current thresholds (≥ ${scan.minNotes} notes, ≥ ${scan.minAgeDays} days).`} />}
    <Denied denied={scan.denied} />
  </>;
}

function StalePanel({ stale, change }) {
  return <section id="consolStale"><Card headingLevel={2} title="Notes to consolidate" className="hm-consolidation-section"
    action={<Action action="consol-stale-toggle" aria-expanded={stale.open}>{stale.open ? 'Hide notes' : 'Find notes'}</Action>}>
    {stale.open ? <div className="hm-consolidation-body">
      <div className="hm-consolidation-controls">
        <Field label="Min notes"><NumberField value={stale.draft.minNotes} min={1} step={1} onValueChange={value => change('minNotes', value)} /></Field>
        <Field label="Min age (days)"><NumberField value={stale.draft.minAgeDays} min={0} step={1} onValueChange={value => change('minAgeDays', value)} /></Field>
        <Action action="consol-stale-scan" variant="primary">Scan</Action>
      </div>
      <div id="consolStaleResults" className="hm-consolidation-body"><StaleResults scan={stale.scan} /></div>
    </div> : <p className="hm-consolidation-muted">Check for accumulated notes using minimum note count and age. This scan runs on demand.</p>}
  </Card></section>;
}

function JobDrawer({ inspector, dismiss }) {
  return <Drawer closeLabel="Close job details" open={!!inspector} onOpenChange={open => { if (!open) dismiss(); }} title={jobDrawerTitle(inspector?.job?.space_id)}
    footer={<>{inspector && !inspector.refreshUnavailable ? <Action action="consol-job-refresh">Refresh job</Action> : null}<DrawerClose>Close</DrawerClose></>}>
    {inspector ? <div className="hm-consolidation-detail">
      {inspector.refreshUnavailable ? <Banner title="Not available">Refresh unavailable. Sign out and sign in again.</Banner> : <>
        <div id="consolJobFreshness" className="hm-consolidation-muted">
          {inspector.lastSuccess ? <>Last updated <When iso={inspector.lastSuccess} /></> : null}
          {inspector.stale ? <Banner status="warning" title="Job data is stale">{inspector.stale.message}</Banner> : null}
        </div>
        {inspector.job ? <div id="consolJobSnapshot"><JobInspector view={inspector.job} CopyComponent={Copy} designSystem /></div>
          : inspector.error?.unavailable ? <Banner title="Not available">{inspector.error.message}</Banner>
            : inspector.error ? <Banner status="danger" title="Could not read job">{inspector.error.message}</Banner>
              : <Loading>Loading job status…</Loading>}
      </>}
    </div> : null}
  </Drawer>;
}

function BulkBody({ bulk }) {
  if (bulk.phase === 'loading') return <Loading>{bulk.message}</Loading>;
  if (bulk.phase === 'unavailable') return <Banner title="Not available">{bulk.message}</Banner>;
  if (bulk.phase === 'error') return <Banner status="danger" title={bulk.message}>{bulk.detail}</Banner>;
  if (bulk.phase === 'empty') return <EmptyState headingLevel={3} title={bulk.message} />;
  if (bulk.phase === 'confirm') {
    return <>
      <p>{bulk.message} {bulk.scopeCopy}</p>
      <ul className="hm-consolidation-list hm-consolidation-confirm">{bulk.spaces.map(space => <li key={space}><Copy value={space} /></li>)}</ul>
    </>;
  }
  return <>
    {bulk.aborted ? <Banner status="warning" title="Rate limited by the gateway">
      {`The batch was stopped after ${bulk.results.length} of ${bulk.planned} spaces. No automatic retry.`}</Banner>
      : <p>{`Submitted ${bulk.results.length} consolidation(s). "running"/"queued" mean the job was accepted.`}</p>}
    <div className="hm-consolidation-table"><Table density="compact">
      <TableHeader><TableRow><TableHead scope="col">Space</TableHead><TableHead scope="col">Status</TableHead><TableHead scope="col">Message</TableHead></TableRow></TableHeader>
      <TableBody>{bulk.results.map((row, index) => <TableRow key={`${row.space_id}:${index}`}>
        <TableCell><Copy value={row.space_id} /></TableCell>
        <TableCell><Lozenge status={STATUS[row.severity] || 'neutral'}>{row.status}</Lozenge></TableCell>
        <TableCell>{row.message}</TableCell>
      </TableRow>)}</TableBody>
    </Table></div>
  </>;
}

function Bulk({ bulk, dismiss, confirm }) {
  const footer = bulk?.phase === 'confirm'
    ? <><DialogClose>Cancel</DialogClose><Button variant="primary" disabled={bulk.submitting} onClick={confirm}>{bulk.submitting ? 'Working…' : 'Consolidate all'}</Button></>
    : <DialogClose>Close</DialogClose>;
  return <Dialog open={!!bulk} onOpenChange={open => { if (!open) dismiss(); }} title={bulk?.title || 'Consolidate all stale'} size={bulk?.phase === 'summary' ? 'lg' : 'md'} footer={footer}>
    {bulk ? <div className="hm-consolidation-detail"><BulkBody bulk={bulk} /></div> : null}
  </Dialog>;
}

export function ConsolidationPage({ page }) {
  const s = page.snapshot, root = useRef(null), focus = useRef(null);
  // A repaint that moves the focused Details button keeps the keyboard on it.
  useLayoutEffect(() => {
    const jobId = focus.current;
    if (jobId && (document.activeElement === document.body || !document.activeElement)) {
      const target = [...(root.current?.querySelectorAll('[data-action="consol-job"]') || [])].find(button => button.dataset.jobId === jobId);
      (target || document.getElementById('content'))?.focus({ preventScroll: true });
    }
    return () => {
      const active = document.activeElement;
      focus.current = root.current?.contains(active) && active.dataset.action === 'consol-job' ? active.dataset.jobId : null;
    };
  }, [s]);
  const actions = s.invalid ? null : <div className="hm-consolidation-actions">
    <Action action="consol-refresh">Refresh</Action>
    <Action action="consol-picker" variant="primary">Start a consolidation</Action>
  </div>;
  return <div id="consolPage" ref={root} className={`hm-consolidation${s.embedded ? ' hm-consolidation-embedded' : ''}`} data-consolidation-presentation="design-system">
    <header className="hm-consolidation-heading">
      {s.embedded ? <h2>Consolidation</h2> : <div>
        <p className="hm-consolidation-eyebrow">Memory maintenance</p>
        <h1>Consolidation</h1>
        <p className="hm-consolidation-muted">Jobs that save SHORT notes into MID memory.</p>
      </div>}
      {actions}
    </header>
    {s.invalid ? <Banner status="danger" title="Invalid space id" actions={<Link href="#/consolidation">All spaces</Link>} /> : <>
      {s.scope && !s.embedded ? <p className="hm-consolidation-scope">Space: <strong>{s.scope}</strong> · <Link href="#/consolidation">All spaces</Link></p> : null}
      {s.subtitle?.live ? <p id="consolSubtitle" className="hm-consolidation-live">{s.subtitle.live}</p> : null}
      <div id="consolFreshness" className="hm-consolidation-freshness">
        {s.freshness.lastSuccess ? <p className="hm-consolidation-muted">Last updated <When iso={s.freshness.lastSuccess} /></p> : null}
        {s.freshness.stale ? <Banner status="warning" title="Consolidation data is stale">{s.freshness.message}</Banner> : null}
        {s.unavailable && s.lanes ? <Banner title="Not available">{s.unavailable}</Banner> : null}
      </div>
      <div id="consolLanes" className="hm-consolidation-body"><Lanes s={s} /></div>
      {s.stale ? <StalePanel stale={s.stale} change={page.change} /> : null}
    </>}
    <JobDrawer inspector={s.inspector} dismiss={page.dismissInspector} />
    <Bulk bulk={s.bulk} dismiss={page.dismissBulk} confirm={page.confirmBulk} />
  </div>;
}
