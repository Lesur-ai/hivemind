import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Badge, Banner, Button, Dialog, DialogClose, Field, Input, Link, Select, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@lesur-ai/hivemind-ui';
import { canManageSettings } from './settings-data.js';
import { activeStatus } from './activity-data.js';
import { activityHash } from './activity-route.js';
import { canCollectGarbage, compactionFailure, compactionFiles, compactionJob, compactionReport, gcChallenge, gcScanRows, gcSelectedSources, gcUnavailableToSession, knownBytes, maintenanceMessage } from './maintenance.js';

const instant = value => typeof value === 'string' && value && typeof window.fmtTimestamp === 'function' ? window.fmtTimestamp(value).text : '—';
const ServerMessage = ({ children }) => children ? <p className="hm-space-settings-muted">Server message: <span lang="en">{children}</span></p> : null;

// Per-file evidence of a compaction scan or apply, from the server's own fields.
function CompactionFiles({ result }) {
  const files = compactionFiles(result), applied = result?.dry_run === false;
  if (!files.length) return null;
  return <>
    <Table density="compact" aria-label="Memory Bank files"><TableHeader><TableRow><TableHead>File</TableHead><TableHead>Size</TableHead>
      <TableHead>Limit</TableHead>{applied ? <TableHead>After</TableHead> : null}<TableHead>Result</TableHead></TableRow></TableHeader>
      <TableBody>{files.map((file, index) => <TableRow key={`${file.filename}:${index}`}><TableCell>{file.filename}</TableCell><TableCell>{file.size}</TableCell>
        <TableCell>{file.limit}</TableCell>{applied ? <TableCell>{file.after}</TableCell> : null}<TableCell>{file.outcome}</TableCell></TableRow>)}</TableBody></Table>
    <details className="hm-maintenance-details"><summary>Technical details</summary><dl className="hm-maintenance-facts">
      {result.preimage_id ? <div><dt>Preimage</dt><dd><code>{String(result.preimage_id)}</code></dd></div> : null}
      {files.map((file, index) => <div key={index}><dt>{file.filename || 'Unnamed file'}</dt><dd>Source SHA-256 <code>{file.source || '—'}</code> · Result SHA-256 <code>{file.result || '—'}</code>{file.failure ? <> · File failure: <code>{file.failure}</code></> : null}</dd></div>)}
    </dl></details>
  </>;
}

// Recovery facts of a refused, partial or interrupted compaction. Nothing is retried.
function CompactionFailure({ result }) {
  const failure = compactionFailure(result);
  return <div className="hm-space-settings-stack" data-compaction-failure="">
    <p><strong>{failure.title}</strong></p>
    {failure.conflict ? <p>Consolidation is running for this space. Check again when it is idle.</p> : null}
    {failure.reason ? <p>Failure reason: <code>{failure.reason}</code></p> : null}
    {failure.phase ? <p>Failed during: {failure.phase}</p> : null}
    {failure.appliedBeforeFailure !== null ? <p>Files changed before failure: {failure.appliedBeforeFailure}</p> : null}
    {failure.mutated ? <p><strong>Bank content may have changed.</strong></p> : null}
    {!failure.conflict ? <p>{failure.finalSize ? `Final size: ${failure.finalSize}` : 'Final size could not be verified.'}</p> : null}
    {failure.remediation ? <p>Next step: {failure.remediation}</p> : null}
    {failure.files.length ? <ul>{failure.files.map((file, index) => <li key={index}><strong>{file.filename}</strong>: {file.error}{file.target ? <> · <code>{file.target}</code></> : null}</li>)}</ul> : null}
    {failure.recovery ? <p>Recovery is required. No automatic retry was attempted.</p> : null}
    <CompactionFiles result={result} />
  </div>;
}

function RepairSummary({ result }) {
  const n = value => typeof value === 'number' ? String(value) : '—';
  return <p className="hm-space-settings-muted">{result.mode ? `${result.mode} · ` : ''}scanned {n(result.files_scanned)} · ok {n(result.files_ok)} · to repair {n(result.files_to_repair)} · duplicates {n(result.duplicates_found)}</p>;
}

const RECEIPT_STATUS = { success: 'success', queued: 'information', partial: 'warning', conflict: 'warning', unknown: 'warning', refused: 'danger', blocked: 'danger' };

function GcReceipt({ receipt, focusRef }) {
  return <div ref={focusRef} tabIndex={-1} data-gc-receipt={receipt.kind}>
    <Banner status={RECEIPT_STATUS[receipt.kind] || 'danger'} title={receipt.title} announce>
      <p>{receipt.summary}</p>
      {receipt.reason ? <p>Reason: <code>{receipt.reason}</code></p> : null}
      {receipt.failureReason ? <p>Failure reason: <code>{receipt.failureReason}</code></p> : null}
      <ServerMessage>{receipt.message}</ServerMessage>
    </Banner>
    {receipt.details.length ? <Table density="compact" aria-label="Consolidation by agent"><TableHeader><TableRow><TableHead>Agent</TableHead><TableHead>Status</TableHead>
      <TableHead>Processed</TableHead><TableHead>Reason</TableHead></TableRow></TableHeader><TableBody>{receipt.details.map((row, index) => <TableRow key={index}>
        <TableCell>{row.agent}</TableCell><TableCell>{row.status}</TableCell><TableCell>{row.processed}</TableCell>
        <TableCell>{row.reason ? <code>{row.reason}</code> : '—'}{row.message ? <ServerMessage>{row.message}</ServerMessage> : null}</TableCell></TableRow>)}</TableBody></Table> : null}
  </div>;
}

function GcScan({ scan, proof }) {
  if (!scan) return null;
  if (scan.status === 'loading') return <p role="status">Checking old notes…</p>;
  if (scan.status === 'invalid') return <Banner status="danger" title="Invalid age" announce>Enter a whole number of days, 0 or more. Nothing was sent.</Banner>;
  if (scan.status === 'failed') return <Banner status="danger" title="Check failed" announce>No answer was received. Nothing was changed; check again.</Banner>;
  const data = scan.data || {};
  if (scan.status !== 'ok') return <Banner status="danger" title="Couldn't check old notes" announce>
    {typeof data.reason === 'string' && data.reason ? <p>Reason: <code>{data.reason}</code></p> : null}
    <ServerMessage>{typeof data.message === 'string' ? data.message : ''}</ServerMessage></Banner>;
  const total = Number.isSafeInteger(data.total_old_notes) ? data.total_old_notes : '—';
  const purpose = scan.mode === 'delete' ? 'for deletion' : 'for consolidation';
  // The native store answers with a proposal of selected sources; the legacy journal with per-space counters.
  if (Array.isArray(data.selected_sources)) {
    const sources = gcSelectedSources(data);
    return <div className="hm-space-settings-stack" data-gc-scan="native">
      <p>{`Checked ${purpose}: ${total} old notes (${scan.maxAgeDays} days or older)${sources.unattributed ? ` · ${sources.unattributed} without an author` : ''}`}</p>
      {sources.keys.length ? <ul className="hm-maintenance-keys">{sources.keys.map(key => <li key={key}><code>{key}</code></li>)}</ul> : <p>No old notes.</p>}
      {sources.total > sources.keys.length ? <p className="hm-space-settings-muted">{`and ${sources.total - sources.keys.length} more`}</p> : null}
      {!proof ? <Banner status="warning" title="Cleanup unavailable">This check returned no confirmation token. Check again before any cleanup.</Banner> : null}
    </div>;
  }
  const rows = gcScanRows(data);
  return <div className="hm-space-settings-stack" data-gc-scan="">
    <p>{`Checked ${purpose}: cutoff ${instant(data.cutoff_date)} (${scan.maxAgeDays} days or older) · ${total} old notes · ${knownBytes(data.total_old_size)}`}</p>
    <ServerMessage>{typeof data.message === 'string' ? data.message : ''}</ServerMessage>
    {rows.length ? rows.map(row => <div key={row.id} className="hm-space-settings-stack">
      <p className="hm-space-settings-muted">{`${row.old} of ${row.total} notes old · ${row.size} · oldest ${instant(row.oldest)} · ${row.keys} keys`}</p>
      {row.agents.length ? <span className="hm-space-settings-perms">{row.agents.map(([agent, value]) => <Badge key={agent} color="gray">{`${agent}: ${value}`}</Badge>)}</span> : null}
    </div>) : <p>No old notes.</p>}
    {!proof ? <Banner status="warning" title="Cleanup unavailable">This check returned no confirmation token. Check again before any cleanup.</Banner> : null}
  </div>;
}

/** Old SHORT notes never consolidated: check, then consolidate or delete them. Operators only. */
function OldNotes({ snapshot, gc }) {
  const state = useSyncExternalStore(gc.subscribe, gc.get);
  const [open, setOpen] = useState(false), [step, setStep] = useState('check'), [typed, setTyped] = useState('');
  const opener = useRef(null), receiptRef = useRef(null);
  const proof = gc.proofFor(snapshot.identity);
  const working = !!state.busy || state.scan?.status === 'loading';
  useEffect(() => { if (open && state.receipt) receiptRef.current?.focus(); }, [open, state.receipt]);
  const show = () => { setStep('check'); setTyped(''); setOpen(true); };
  const close = () => { if (state.busy) return; setOpen(false); requestAnimationFrame(() => opener.current?.focus()); };
  const run = (event, name) => {
    // Hold focus inside the dialog before replacing the confirmation button.
    event.currentTarget.closest('[role="dialog"]')?.focus({ preventScroll: true });
    setStep('check');
    void snapshot.act(name, name === 'maintenanceGcDelete' ? { confirmation: typed } : {});
  };
  const unresolved = state.receipt && state.receipt.kind !== 'success';
  const footer = state.receipt || state.busy ? <>
      {state.receipt ? <Button variant="secondary" disabled={working} onClick={() => { gc.clearReceipt(); setStep('check'); }}>Check again</Button> : null}
      <DialogClose disabled={!!state.busy}>Close</DialogClose></>
    : step === 'consolidate' && proof ? <><Button variant="ghost" onClick={() => setStep('check')}>Back</Button>
      <Button variant="primary" disabled={working || !proof || !snapshot.actions.maintenanceGcConsolidate?.enabled} onClick={event => run(event, 'maintenanceGcConsolidate')}>{`Consolidate ${proof?.count ?? 0} notes`}</Button></>
    : step === 'delete' && proof ? <><Button variant="ghost" onClick={() => setStep('check')}>Back</Button>
      <Button variant="danger" disabled={working || typed !== gcChallenge(proof) || !snapshot.actions.maintenanceGcDelete?.enabled} onClick={event => run(event, 'maintenanceGcDelete')}>{`Delete ${proof.count} notes`}</Button></>
    : <><DialogClose>Close</DialogClose>
      {proof && proof.count > 0 && proof.mode === 'consolidate' ? <Button variant="secondary" disabled={working} onClick={() => setStep('consolidate')}>Consolidate…</Button> : null}
      {proof && proof.count > 0 && proof.mode === 'delete' ? <Button variant="danger" disabled={working} onClick={() => { setTyped(''); setStep('delete'); }}>Delete without consolidation…</Button> : null}</>;
  return <>
    <div className="hm-space-settings-row" data-gc-row=""><div><strong>Clean up old SHORT notes</strong>
      <p className="hm-space-settings-muted">Consolidates or deletes notes that were never consolidated after a number of days. Shows the notes first.</p>
      {unresolved && !open ? <p className="hm-space-settings-muted" role="status">{`Last cleanup: ${state.receipt.title}. Check again before any other action.`}</p> : null}</div>
      <Button ref={opener} variant="secondary" size="sm" onClick={show}>Review old notes</Button></div>
    <Dialog open={open} onOpenChange={value => { if (!value) close(); }} title="Clean up old SHORT notes"
      description={`Live notes of ${snapshot.identity.spaceId} older than the age below that were never consolidated. Choose the action before the check: the server binds its answer to it. Nothing changes until you confirm.`} footer={footer}>
      {state.busy ? <p role="status">{state.busy === 'delete' ? 'Deleting old notes…' : 'Consolidating old notes…'}</p>
        : state.receipt ? <GcReceipt receipt={state.receipt} focusRef={receiptRef} />
          : step === 'consolidate' && proof ? <Banner status="information" title={`Consolidate ${proof.count} old notes`}>
            The notes currently eligible are consolidated into the Memory Bank with the language model. The server records a cleanup notice. Partial results are reported as such and never retried.</Banner>
            : step === 'delete' && proof ? <div className="hm-space-settings-stack">
              <Banner status="danger" title={`Delete ${proof.count} notes without consolidation`}>Their content is lost. Only the notes of this exact check ({proof.maxAgeDays} days or older) can be deleted; if they changed, the server refuses.</Banner>
              <Field label={`Type ${gcChallenge(proof)} to confirm`}><Input value={typed} autoComplete="off" spellCheck={false} onChange={event => setTyped(event.target.value)} /></Field>
            </div>
              : <div className="hm-space-settings-stack">
                <div className="hm-space-settings-actions hm-maintenance-age"><Field label="Action"><Select aria-label="Cleanup action" value={state.mode} disabled={working}
                  options={[{ value: 'consolidate', label: 'Consolidate into the Memory Bank' }, { value: 'delete', label: 'Delete without consolidation' }]}
                  onValueChange={value => value && gc.setMode(value)} /></Field>
                  <Field label="Age in days"><Input type="number" min={0} step={1} inputMode="numeric" value={state.age}
                  disabled={working} onChange={event => gc.setAge(event.target.value)} /></Field>
                  <Button variant="secondary" disabled={working || !snapshot.actions.maintenanceGcScan?.enabled} onClick={() => { void snapshot.act('maintenanceGcScan'); }}>Check old notes</Button></div>
                <GcScan scan={state.scan} proof={proof} />
              </div>}
    </Dialog>
  </>;
}

/** Existing manual operations in this space; responses are receipts, never assumed success. */
export function Maintenance({ snapshot, session, gc }) {
  const [dialog, setDialog] = useState(null), [response, setResult] = useState(null), [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState(null), [applied, setApplied] = useState(false);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  if (!canManageSettings(session())) return null;
  async function run(action, input = {}) {
    setBusy(true);
    const value = await snapshot.act(action, input);
    if (alive.current) { setResult(value); setBusy(false); }
    return value;
  }
  function open(kind, action) { setDialog(kind); setSelected(null); setApplied(false); setResult(null); void run(action); }
  async function apply(action, input) {
    setApplied(true);
    await run(action, input);
    if (alive.current) void snapshot.refresh().catch(() => {});
  }
  const alreadyActive = response?.status === 'compaction_in_progress';
  const spaceId = snapshot.identity.spaceId;
  const job = dialog === 'compact' && applied ? compactionJob(alreadyActive ? response.job : response, spaceId) : null;
  const pending = job && activeStatus(job.status);
  const result = compactionReport(response, job);
  const scan = result?.status === 'ok' && !applied;
  const size = scan && result.dry_run !== false && Number.isSafeInteger(result.files_total) && Number.isSafeInteger(result.files_over_limit);
  const repairs = scan && Array.isArray(result.repairs) && Array.isArray(result.duplicates);
  const trash = scan && Array.isArray(result.entries);
  const repairFailures = applied && dialog === 'repair' && [...(result?.repairs || []), ...(result?.duplicates || [])].some(row => !['repaired', 'deleted'].includes(row.status));
  const success = applied && result?.status === 'ok' && !repairFailures;
  const compactFacts = dialog === 'compact' && !pending && result && result.status !== 'ok' && !result.transport_unconfirmed && !['unknown', 'stale', 'refused'].includes(result.status) && !result.code;
  const title = { compact: 'Memory Bank size', repair: 'Fix Memory Bank files', trash: 'Restore SHORT notes' }[dialog];
  return <section className="hm-space-settings-maintenance" aria-labelledby="hmSettingsMaintenance" data-settings-section="maintenance" tabIndex={-1}><h2 id="hmSettingsMaintenance">Maintenance</h2>
    <div className="hm-space-settings-row"><div><strong>Check Memory Bank size</strong><p className="hm-space-settings-muted">Finds MID files too long for the language model. Preview before compaction.</p></div><Button variant="secondary" size="sm" disabled={busy} onClick={() => open('compact', 'settingsCheckSize')}>Check size</Button></div>
    <div className="hm-space-settings-row"><div><strong>Fix Memory Bank files</strong><p className="hm-space-settings-muted">Renames misnamed files and removes duplicates. Shows a preview first.</p></div><Button variant="secondary" size="sm" disabled={busy} onClick={() => open('repair', 'maintenanceRepairScan')}>Check files</Button></div>
    <div className="hm-space-settings-row"><div><strong>Restore SHORT notes</strong><p className="hm-space-settings-muted">Returns retained notes with their original content and attribution. MID is unchanged.</p></div><Button variant="secondary" size="sm" disabled={busy} onClick={() => open('trash', 'maintenanceTrash')}>Review trash</Button></div>
    {gc && canCollectGarbage(session()) ? <OldNotes snapshot={snapshot} gc={gc} />
      : gc && gcUnavailableToSession(session()) ? <div className="hm-space-settings-row" data-gc-row="unavailable"><div><strong>Clean up old SHORT notes</strong>
        <p className="hm-space-settings-muted">The server runs this cleanup only for an operator credential or an admin token, not for a signed-in browser session. Run the MCP tool <code>admin_gc_notes</code> with an operator credential.</p></div></div> : null}
    <Dialog open={!!dialog} onOpenChange={value => { if (!value && !busy) setDialog(null); }} title={title || 'Maintenance'}
      description={dialog === 'compact' && !applied ? 'Checks each MID file against the size limit. Nothing is changed until you confirm compaction.' : 'Review the exact operation and its result in this space.'}
      footer={<><DialogClose disabled={busy}>Close</DialogClose>
        {size && result.files_over_limit > 0 ? <Button variant="primary" disabled={busy} onClick={() => { void apply('maintenanceCompact'); }}>Compact bank</Button> : null}
        {repairs && result.repairs.length + result.duplicates.length > 0 ? <Button variant="primary" disabled={busy} onClick={() => { void apply('maintenanceRepair'); }}>Apply repairs</Button> : null}
        {trash && selected ? <Button variant="primary" disabled={busy} onClick={() => { void apply('maintenanceRestore', { entryId: selected }); }}>Restore original note</Button> : null}</>}>
      {busy ? <p role="status">Working…</p> : size ? <><p>{result.files_total} files checked · {result.files_over_limit} files over the limit · {typeof result.total_size_before === 'number' ? `${result.total_size_before} B` : 'unknown size'} in total.</p>
        {result.files_over_limit > 0 ? <p>Compaction uses the language model, retains a preimage and replaces the oversized files. Existing recovery rules apply if interrupted. Check Activity before starting another compaction.</p> : null}
        <CompactionFiles result={result} /></>
        : repairs ? <><p>{result.repairs.length} files to move · {result.duplicates.length} duplicates to remove.</p><RepairSummary result={result} /><ul>{result.repairs.map((row, index) => <li key={`move-${index}`}>Move: {row.original_relpath} → {row.sanitized}</li>)}{result.duplicates.map((row, index) => <li key={`delete-${index}`}>Remove duplicate: {row.relpath} (keep {row.canonical})</li>)}</ul></>
          : trash ? <>{result.entries.length ? <Table density="compact" aria-label="Retained SHORT notes" className="hm-maintenance-trash"><TableHeader><TableRow><TableHead>Note</TableHead><TableHead>Agent</TableHead><TableHead>Action</TableHead></TableRow></TableHeader><TableBody>
            {result.entries.map(row => <TableRow key={row.entry_id}><TableCell>{row.preview || row.source_filename}</TableCell><TableCell>{row.agent || 'Unattributed'}</TableCell><TableCell><Button size="sm" variant="secondary" aria-pressed={selected === row.entry_id} onClick={() => setSelected(row.entry_id)}>Select note</Button></TableCell></TableRow>)}</TableBody></Table> : <p>No restorable notes.</p>}
            {selected ? <Banner status="warning" title="Restore the original note">The note returns to SHORT for a future consolidation. This does not undo its earlier consolidation into MID.</Banner> : null}</>
            : pending ? <Banner status={alreadyActive ? 'warning' : 'information'} title={`Compaction ${alreadyActive ? 'already ' : ''}${job.status}`} announce>
              <p>{alreadyActive ? 'No additional compaction was requested.' : 'The server accepted the job and will process it in the background.'}</p>
              <p>Job ID: <code>{job.job_id}</code></p>
              <Link className="hm-compaction-activity-link" href={activityHash(spaceId, { family: 'compaction', job: job.job_id })}>View in Activity</Link>
            </Banner>
            : success ? <><Banner status="success" title="Maintenance complete" announce>{dialog === 'compact' ? `Bank size: ${knownBytes(result.total_size_before)} → ${knownBytes(result.total_size_after)}.`
              : dialog === 'repair' ? result.message : result.results?.map(row => row.status === 'already_active' ? 'Original note already active.' : 'Original note restored.').join(' ')}</Banner>
              {dialog === 'compact' ? <>{typeof result.total_size_after !== 'number' ? <p>Final size could not be verified.</p> : null}<CompactionFiles result={result} /></> : null}
              {dialog === 'repair' ? <RepairSummary result={result} /> : null}</>
              : result ? <Banner status="danger" title={result.status === 'partial' || repairFailures ? 'Operation incomplete' : 'Operation not confirmed'} announce>{repairFailures ? 'Some repairs were not completed. Review the file results before retrying.' : maintenanceMessage(result)}</Banner> : null}
      {!busy && compactFacts ? <CompactionFailure result={result} /> : null}
      {applied && dialog === 'repair' ? <ul>{[...(result?.repairs || []), ...(result?.duplicates || [])].map((row, index) => <li key={index}>{row.original_relpath || row.relpath}: {row.status || 'unconfirmed'}</li>)}</ul> : null}
      {result?.preimage_id ? <p>Retained preimage: {String(result.preimage_id)}</p> : null}
      {result?.rollback_outcome !== undefined && result?.rollback_outcome !== null && result?.rollback_outcome !== '' ? <p>Recovery: {String(result.rollback_outcome)}</p> : null}
      {Array.isArray(result?.results) && !success ? <ul>{result.results.map(row => <li key={row.entry_id}>{row.status}</li>)}</ul> : null}
      {result?.results?.some(row => row.trash_entry_retained) ? <p>The note is active; its trash entry was retained. Refresh before retrying.</p> : null}
    </Dialog>
  </section>;
}
