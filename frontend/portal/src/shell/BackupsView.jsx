import React, { useEffect, useRef, useState } from 'react';
import { Badge, Banner, Button, Card, EmptyState, Field, FileUpload, Icon, Input, Link, Lozenge, Select, Spinner, ArrowClockwiseIcon } from '@lesur-ai/hivemind-ui';
import { legacy } from './legacy.js';
import { backupRows, restorableInPlace } from './space-base/recovery.js';
import './backups.css';

// A legacy restore is data only: it never restores token allowlists (#1631, as the
// historical modal said). The operator must not repair access by recreating the space.
export const legacyRestored = <>Legacy restore completed. LONG coverage remains unverified. <strong>Access was not restored.</strong> A stored global admin may use <code>space_invite_token</code>; bootstrap must use <code>admin_update_token</code> or <code>admin_bulk_update_tokens</code>. Never delete and recreate this space to repair access.</>;
const TERMINAL = new Set(['complete','failed','recovery_required','restored','legacy','unverified']);
const LABEL = {preparing:'Preparing', draining:'Waiting for accepted writes', capturing:'Capturing all memories',
  verifying:'Verifying the archive', resuming:'Resuming writes', complete:'Complete', failed:'Failed', recovery_required:'Operator recovery required',
  unverified:'Status unverifiable', restore_preparing:'Preparing restore', restoring:'Restoring', restored:'Restored', legacy:'Historical copy'};
// Status is a Lozenge (DS: Badge colors categorize, never carry status).
const tone = state => state === 'complete' || state === 'restored' ? 'success' : state === 'failed' || state === 'recovery_required' ? 'danger'
  : state === 'unverified' ? 'warning' : TERMINAL.has(state) ? 'neutral' : 'information';
const message = data => data?.message || data?.code || 'Request unavailable. Refresh before retrying.';
const size = value => typeof value === 'number' ? `${(value/1048576).toFixed(1)} MiB` : '—';
const instant = value => value ? legacy.fmtTimestamp(value).text : '—';
// #1975: only a complete point proves its SHORT/MID/LONG coverage; every other row reads "Not verified".
const covered = row => row.coverage === 'SHORT/MID/LONG' && row.state === 'complete';
// Archive format and observed verification are separate facts.
const format = row => row.state === 'legacy' ? 'Historical S3 copy' : /\/full-[0-9a-f]{32}$/.test(String(row.backup_id)) ? 'Complete archive' : 'Not recorded';
const coverageText = row => covered(row) ? 'SHORT · MID · LONG' : 'Not verified';

// #1991: the archive pickers keep the accepted types of the former native input. No
// size limit applies here: the server checks its temporary capacity during import.
const ARCHIVE_TYPES = '.tar.gz,application/gzip';
const archiveMessages = {wrongType: name => `"${name}" is not a .tar.gz archive.`};
/** One DS archive picker; the selection is the single controlled file. */
const ArchivePicker = ({ file, onChange, disabled, chooseLabel }) => <FileUpload accept={ARCHIVE_TYPES} files={file ? [file] : []}
  onFilesChange={selected => onChange(selected[0] || null)} disabled={disabled} dropLabel="Drop the archive here or choose it"
  chooseLabel={chooseLabel} messages={archiveMessages} />;

export function BackupDetails({ detail, browser }) {
  const personal = detail.kind === 'personal';
  const summary = [['Space',detail.space_id],['Created',instant(detail.timestamp)],['Description',detail.description || '—']];
  const fields = personal ? [...summary, ['Coverage','SHORT · MID'], ['Size',size(detail.total_size)]]
    : detail.attempt_only ? [['Space',detail.space_id],['Operation',detail.operation_id]] : [...summary,
      ...(detail.kind === 'restore' ? [] : [['Format',format(detail)]]),
      ['Coverage',<>{coverageText(detail)}{!covered(detail) && detail.coverage ? <> (recorded as <code>{detail.coverage}</code>)</> : null}</>],
      ['Archive',size(detail.size ?? detail.total_size)],...(detail.files_count !== undefined ? [['Objects',String(detail.files_count)]] : []),['Product version',detail.product_version || 'Not verified'],['Captured',instant(detail.captured_at)],
      ['SHA256',detail.sha256 || 'Not recorded'],['Operation',detail.operation_id || 'Legacy point'],
      ...(detail.import_source ? [['Imported from',`Hivemind ${detail.import_source.format} archive`],
        ['Ontology',detail.import_source.ontology ? `${detail.import_source.ontology.name}, resolved in the target library (sha256 ${detail.import_source.ontology.sha256})` : 'No LONG memory imported']] : [])];
  return <div className="hm-backups-detail">{personal ? <Badge className="hm-backups-state">Personal copy</Badge>
    : <Lozenge className="hm-backups-state" status={tone(detail.state)}>{LABEL[detail.state] || detail.state}</Lozenge>}
    <dl>{fields.map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    {personal ? <Banner title="Personal copy">LONG documents are outside this copy. Changes made during the copy may appear in the archive.</Banner>
      : detail.attempt_only ? <Banner title="Restore status only">Destination access is not active. Use the operation ID when inspecting recovery. Do not retry into a partially restored destination.</Banner> : detail.state === 'legacy' ? <Banner status="warning" title="Historical backup">Complete LONG coverage and a consistent capture are not verified for this point.</Banner> : <Card title="Archive contents"><p>SHORT notes and state, MID rules and memory bank, LONG original files, retained text, exact frozen ontology, graph, vectors and embedding identity.</p>
      <p>Memory namespaces: {Object.entries(detail.namespaces || {}).map(([key,value]) => `${key}: ${value}`).join(', ') || 'Not yet captured'}</p></Card>}
    {!personal && !detail.attempt_only ? <Banner title="Restoration">{detail.state === 'legacy' ? <p>{browser
        ? 'This historical S3 copy requires the legacy restore procedure. Its LONG coverage is unverified.'
        : 'This historical S3 copy uses the guarded legacy Restore action. Complete-archive import cannot read this format; LONG coverage is unverified.'}</p> : <p>{browser ? 'Download, then import it as a new space from Create space on a deployment running the same product version. Writes pause across that deployment while it restores.' : 'Download, then import on a qualified empty recovery instance running the same product version.'} The original identity is retained; an existing space is never overwritten.</p>}
      {detail.restore_reason ? <p>This point requires a separate recovery procedure: {detail.restore_reason}.</p> : <p>Archive and target checks run again before restoration.</p>}</Banner> : null}
    {detail.state === 'unverified' ? <Banner status="warning" title="Status unverifiable">The attempt or local maintenance inventory cannot currently be verified. Download and deletion stay disabled; refresh after operator inspection.</Banner> : null}
    {detail.state === 'recovery_required' ? <Banner status="danger" title="Operator recovery required">The freeze is retained. Use the documented operator inventory and verified repair procedure; retrying or deleting this attempt cannot clear it.</Banner> : null}
  </div>;
}

const POLL_MS = 5000;
const validId = id => /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id);
const spaceLink = id => `#/spaces/${encodeURIComponent(id)}`;

/**
 * #2118 R1: the backups of one space, read by `backup_list({space_id})`, which the
 * server also answers while that space is absent or still preparing. Space
 * metadata is never needed. Refreshes every 5 s while a row is still running and,
 * for a just-accepted import, until its first row appears.
 */
function useSpaceBackups(spaceId, { awaitFirst = false } = {}) {
  const [state, setState] = useState({ status: 'idle', rows: null, message: '' });
  const flight = useRef(0), generation = useRef(legacy.currentSessionGeneration?.());
  useEffect(() => {
    if (!spaceId) { setState({ status: 'idle', rows: null, message: '' }); return undefined; }
    let alive = true, timer = null;
    const current = request => alive && request === flight.current
      && (!legacy.sessionGenerationIsCurrent || legacy.sessionGenerationIsCurrent(generation.current));
    async function read() {
      const request = ++flight.current;
      let data;
      try { data = await legacy.callTool('backup_list', { space_id: spaceId }); } catch (_) { data = null; }
      if (!current(request)) return;
      const ok = data?.status === 'ok' && Array.isArray(data.backups);
      const rows = ok ? backupRows(data, spaceId) : null;
      setState(previous => ok ? { status: 'ok', rows, message: '' }
        : { status: 'error', rows: previous.rows, message: message(data) });
      if (!ok || (awaitFirst && !rows.length) || rows.some(row => !TERMINAL.has(row.state))) timer = setTimeout(read, POLL_MS);
    }
    setState({ status: 'loading', rows: null, message: '' });
    void read();
    return () => { alive = false; ++flight.current; clearTimeout(timer); };
  }, [spaceId, awaitFirst]);
  return state;
}

/** One status line: state, operation and what it means for writes. */
function StatusRow({ row, spaceId }) {
  const running = !TERMINAL.has(row.state);
  return <div className="hm-backups-detail" data-import-status={row.state}>
    <Lozenge className="hm-backups-state" status={tone(row.state)}>{LABEL[row.state] || row.state}</Lozenge>
    <dl><div><dt>Started</dt><dd>{instant(row.timestamp)}</dd></div>
      <div><dt>Operation</dt><dd>{row.operation_id || 'Not recorded'}</dd></div></dl>
    {running ? <p className="hm-shell-muted" role="status">Writes pause across the deployment until it finishes. This status refreshes every 5 seconds.</p> : null}
    {row.state === 'restored' ? <Link href={spaceLink(spaceId)}>Open {spaceId}</Link> : null}
    {row.state === 'failed' ? <Banner status="danger" title="Import failed">The space was not activated. Use the operation ID when inspecting it; do not retry into a partially restored destination.</Banner> : null}
    {row.state === 'recovery_required' ? <Banner status="danger" title="Operator recovery required">The write pause is retained. Use the documented operator inventory and verified repair procedure with this operation ID; retrying cannot clear it.</Banner> : null}
    {row.state === 'unverified' ? <Banner status="warning" title="Status unverifiable">The attempt cannot currently be verified. Refresh after operator inspection.</Banner> : null}
  </div>;
}

/** Newest import attempt of a space (rows are newest first), whatever its state. */
const latestAttempt = rows => rows?.find(item => item.kind === 'restore' || item.attempt_only) || null;

/** The newest attempt of an imported space, followed in the wizard (#2118 R1). */
export function ImportStatus({ spaceId }) {
  const backups = useSpaceBackups(spaceId, { awaitFirst: true });
  const row = latestAttempt(backups.rows) || backups.rows?.[0];
  return <div data-import-status-card=""><Card title="Import status">
    {backups.status === 'error' ? <Banner status="warning" title="Status unavailable">{backups.message} Retrying in 5 seconds.</Banner> : null}
    {row ? <StatusRow row={row} spaceId={spaceId} />
      : backups.status === 'ok' ? <p role="status">Waiting for the first status of {spaceId}. Retrying in 5 seconds.</p>
      : backups.status !== 'error' ? <div role="status"><Spinner label="Reading the import status" /> Reading the import status…</div> : null}
  </Card></div>;
}

const copyLabel = row => `${instant(row.timestamp)} · ${typeof row.description === 'string' && row.description.trim() ? row.description : 'Historical copy'}`;

/**
 * #2118 R1 (PD decision): a historical copy is restored only into an absent space,
 * so it is a source of the Create space wizard, for operators. The server answers
 * the read and admits the restore; the space never needs to exist.
 */
export function BackupRestore({ browser, spaceId, onSpaceId, idInput, onBusy, onState, InputControl = Input }) {
  const [lookup, setLookup] = useState(''), [chosen, setChosen] = useState(''), [confirmation, setConfirmation] = useState('');
  const [busy, setBusy] = useState(false), [outcome, setOutcome] = useState(null);
  const active = useRef(true), generation = useRef(legacy.currentSessionGeneration?.());
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  useEffect(() => { onBusy?.(busy); }, [busy]);
  const id = spaceId.trim(), valid = validId(id);
  const backups = useSpaceBackups(lookup);
  const restorable = (backups.rows || []).filter(row => restorableInPlace(row, browser));
  // R2: the latest import attempt stays visible after it ends (operation ID, recovery
  // guidance, restored link); any other running row is shown too.
  const attempt = latestAttempt(backups.rows) || (backups.rows || []).find(row => !TERMINAL.has(row.state)) || null;
  const row = restorable.find(item => item.backup_id === chosen);
  const done = outcome?.status === 'restored';
  const ready = !!row && lookup === id && confirmation === id && !busy && !done;
  useEffect(() => { onState?.({ ready, accepted: done }); }, [ready, done]);
  const current = () => active.current && (!legacy.sessionGenerationIsCurrent || legacy.sessionGenerationIsCurrent(generation.current));
  const find = () => { if (valid && !busy) { setLookup(id); setChosen(''); setConfirmation(''); setOutcome(null); } };
  async function submit(event) {
    event.preventDefault();
    if (!ready) return;
    setBusy(true); setOutcome(null);
    let result;
    try { result = await legacy.callTool('backup_restore', { backup_id: row.backup_id, confirm: true }); } catch (error) {
      if (current()) { setOutcome({ status: 'unknown', text: `${error?.message || 'Response unavailable.'} The restore may or may not have run; find the backups again before retrying.` }); setBusy(false); }
      return;
    }
    if (!current()) return;
    setBusy(false);
    setOutcome(result?.status === 'ok' ? { status: 'restored', space: id } : { status: 'refused', text: message(result) });
  }
  return <form id="hmRestoreBackup" className="hm-backups-form" noValidate onSubmit={submit} aria-busy={busy || undefined} data-backup-restore="">
    {browser ? null : <p className="hm-shell-muted">Restores a backup of a deleted space under its original ID. A space that still exists is never overwritten: delete it first.</p>}
    <Field label={browser ? 'Original space ID' : 'Deleted space ID'} required
      description={browser ? 'The ID recorded in the archive.' : 'The ID of the space the backup was taken from. It must not exist on this deployment.'}>
      <InputControl ref={idInput} value={spaceId} disabled={busy || done} maxLength={64} autoComplete="off" spellCheck={false}
        onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); find(); } }}
        onChange={event => { onSpaceId(event.target.value); setLookup(''); setChosen(''); setConfirmation(''); setOutcome(null); }} />
      </Field>
    <div className="hm-backups-actions hm-backups-lookup"><Button type="button" variant="secondary" disabled={!valid || busy || done} onClick={find}>{browser ? 'Find import' : 'Find backups'}</Button></div>
    {lookup && backups.status === 'loading' ? <div role="status"><Spinner label="Finding backups" /> Finding backups…</div> : null}
    {lookup && backups.status === 'error' && !backups.rows ? <Banner status="danger" title="Couldn't read the backups" announce>{backups.message} Nothing was changed.</Banner> : null}
    {lookup && backups.rows && !backups.rows.length ? <Banner title={`No backup of ${lookup}`} announce>This deployment lists no backup for this space ID.</Banner> : null}
    {attempt ? <div data-import-status-card=""><Card title={TERMINAL.has(attempt.state) ? 'Latest import' : 'Import in progress'}><StatusRow row={attempt} spaceId={lookup} /></Card></div> : null}
    {lookup && backups.rows?.length && !restorable.length && !attempt ? <Banner title="No copy to restore here" announce>{browser
      ? 'Historical copies use the legacy restore procedure; a browser session cannot restore them. A complete archive is imported with A complete archive.'
      : 'No historical copy of this space can be restored here. A complete archive is imported with A complete archive.'}</Banner> : null}
    {restorable.length ? <><Field label="Backup to restore" required description="Changes made after this backup are not restored.">
      <Select aria-label="Backup to restore" value={chosen} disabled={busy || done} onValueChange={value => { setChosen(value ?? ''); setOutcome(null); }}
        options={[{ value: '', label: 'Select a backup' }, ...restorable.map(item => ({ value: item.backup_id, label: copyLabel(item) }))]} /></Field>
      <Field label={`Type ${lookup} to confirm`}><InputControl value={confirmation} disabled={busy || done || !row} autoComplete="off" spellCheck={false}
        onChange={event => setConfirmation(event.target.value)} /></Field></> : null}
    {done ? <Banner status="success" title={`Space restored · ${outcome.space}`} announce>{legacyRestored} <Link href={spaceLink(outcome.space)}>Open {outcome.space}</Link></Banner> : null}
    {outcome?.status === 'refused' ? <Banner status="danger" title="Restore refused" announce>{outcome.text}</Banner> : null}
    {outcome?.status === 'unknown' ? <Banner status="warning" title="Restore outcome unknown" announce>{outcome.text}</Banner> : null}
  </form>;
}

/**
 * #2118: importing a complete archive creates a space, so it is a choice of the
 * Create space wizard. Same transfer, validation and confirmation as the former
 * global Backups page; the server admits the import (operator, new destination).
 */
export function ArchiveImport({ browser, spaceId, onSpaceId, idInput, onBusy, onState, InputControl = Input }) {
  const [format, setFormat] = useState('1.7'), [file, setFile] = useState(null), [longFile, setLongFile] = useState(null);
  const [confirmation, setConfirmation] = useState(''), [busy, setBusy] = useState(false), [outcome, setOutcome] = useState(null);
  const active = useRef(true), generation = useRef(legacy.currentSessionGeneration?.());
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  useEffect(() => { onBusy?.(busy); }, [busy]);
  const id = spaceId.trim();
  const valid = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id);
  const ready = valid && !!file && confirmation === id && !busy && outcome?.status !== 'accepted';
  useEffect(() => { onState?.({ ready, accepted: outcome?.status === 'accepted' }); }, [ready, outcome]);
  const current = () => active.current && (!legacy.sessionGenerationIsCurrent || legacy.sessionGenerationIsCurrent(generation.current));
  async function submit(event) {
    event.preventDefault();
    if (!ready) return;
    setBusy(true); setOutcome(null);
    let result;
    try {
      result = await legacy.backupArchiveTransfer(`${id}/full-${'0'.repeat(32)}`, format === '1.6' ? { space: file, long: longFile } : file);
    } catch (error) {
      if (current()) { setOutcome({ status: 'unknown', text: `${error?.message || 'Response unavailable.'} The import may or may not have started; check the space list before retrying.` }); setBusy(false); }
      return;
    }
    if (!current()) return;
    setBusy(false);
    setOutcome(['ok', 'accepted', 'created'].includes(result?.status) ? { status: 'accepted', space: id } : { status: 'refused', text: message(result) });
  }
  return <form id="hmImportArchive" className="hm-backups-form" noValidate onSubmit={submit} aria-busy={busy || undefined} data-archive-import="">
    <p className="hm-shell-muted">{browser ? 'Restores the archived identity as a new space. Existing, deleted or occupied destinations are refused. Writes pause across the deployment while it runs.'
      : 'Restores the original identity on an empty, isolated recovery instance. Same product version required.'}</p>
    {browser ? <Field label="Archive format"><Select value={format} disabled={busy} onValueChange={value => { setFormat(value || '1.7'); setFile(null); setLongFile(null); }}
      options={[{ value: '1.7', label: 'Hivemind 1.7 complete archive' }, { value: '1.6', label: 'Hivemind 1.6 space archive' }]} /></Field> : null}
    <Field label="Original space ID" required description="The space ID recorded in the archive. It must not exist on this deployment.">
      <InputControl ref={idInput} value={spaceId} disabled={busy} maxLength={64} autoComplete="off" spellCheck={false} onChange={event => { onSpaceId(event.target.value); setConfirmation(''); }} /></Field>
    {/* Keyed by format: a format switch clears the selection and the picker's own validation message. */}
    <Field key={`archive-${format}`} label={format === '1.6' ? '1.6 space archive' : 'Archive'}
      description={format === '1.6' ? 'Core space backup or export of the 1.6 space.' : 'Complete archive; temporary disk capacity is checked on the server.'}>
      <ArchivePicker file={file} onChange={setFile} disabled={busy} chooseLabel={format === '1.6' ? 'Choose 1.6 space archive' : 'Choose .tar.gz archive'} /></Field>
    {format === '1.6' ? <><Field label="LONG archive" description="Required when the 1.6 space used LONG memory. Its originals must be included.">
      <ArchivePicker file={longFile} onChange={setLongFile} disabled={busy} chooseLabel="Choose its LONG archive" /></Field>
      <Banner title="Hivemind 1.6 import">Notes, rules and bank are restored as archived. The LONG ontology named by the archive is resolved in this deployment's library, frozen and shown in the import details.</Banner></> : null}
    <Field label={`Type ${valid ? id : 'the original space ID'} to confirm`}><InputControl value={confirmation} disabled={busy || !valid} autoComplete="off" spellCheck={false}
      onChange={event => setConfirmation(event.target.value)} /></Field>
    {outcome?.status === 'accepted' ? <><Banner status="success" title={`Import accepted · ${outcome.space}`} announce>
      Its status follows below. Closing this dialog does not stop the import; find its status again with Create space › Archive import status.</Banner>
      <ImportStatus spaceId={outcome.space} /></> : null}
    {outcome?.status === 'refused' ? <Banner status="danger" title="Import refused" announce>{outcome.text}</Banner> : null}
    {outcome?.status === 'unknown' ? <Banner status="warning" title="Import outcome unknown" announce>{outcome.text}</Banner> : null}
  </form>;
}

/**
 * #1874: the global Maintenance destination only chooses a space. Its one
 * read is the visible space list; nothing runs before the person opens the
 * space's Settings › Maintenance, where its own rights and guards apply.
 */
export function MaintenanceEntry({ view }) {
  const [spaces, setSpaces] = useState(null), [error, setError] = useState(''), [space, setSpace] = useState('');
  const flight = useRef(0), active = useRef(true);
  const current = () => active.current && view.owner.isCurrent();
  async function load() {
    const request = ++flight.current;
    setError('');
    let data;
    try { data = await legacy.callTool('space_list', { include_counts: false }); } catch (_) { data = null; }
    if (!current() || request !== flight.current) return;
    if (data?.status === 'ok' && Array.isArray(data.spaces)) setSpaces(data.spaces.filter(item => typeof item?.space_id === 'string'));
    else { setSpaces(null); setError(message(data)); }
  }
  useEffect(() => { active.current = true; void load(); return () => { active.current = false; ++flight.current; }; }, [view]);
  const listed = (spaces || []).some(item => item.space_id === space);
  // A token session needs a manage tier; a signed-in session's rights are per space and shown in Settings.
  const canMaintain = view.identity?.auth_mode === 'browser' || ['manage', 'admin'].some(tier => view.identity?.permissions?.includes(tier));
  return <section className="hm-backups" aria-labelledby="maintenance-title" data-maintenance-entry="">
    <header className="hm-backups-heading"><div><p className="hm-backups-muted">Operator tools</p><h1 id="maintenance-title">Maintenance</h1>
      <p>Maintenance runs inside each space, in its Settings. Choose a space to open it; nothing runs until you start an action there.</p></div>
      <Button variant="secondary" onClick={() => void load()}><Icon icon={ArrowClockwiseIcon} />Refresh</Button></header>
    {error ? <Banner title="Couldn't load spaces" status="danger" announce>{error} Nothing was changed.</Banner> : null}
    {!canMaintain ? <Banner title="Maintenance needs manage rights" status="warning">This session can't maintain spaces. Each space's Settings shows only what you may run.</Banner> : null}
    {spaces === null && !error ? <div role="status"><Spinner label="Loading spaces" /> Loading spaces…</div>
      : spaces !== null && !spaces.length ? <Card><EmptyState title="No space available" description="This session can't see any space to maintain." /></Card>
      : spaces !== null ? <Card title="Choose a space" description="Memory Bank size, file repair, retained SHORT notes and, for operators, cleanup of old SHORT notes. Your rights on that space decide which actions appear.">
        <div className="hm-backups-toolbar"><Field label="Space"><Select aria-label="Space to maintain" value={space} onValueChange={value => setSpace(value ?? '')}
          disabled={!canMaintain} options={[{ value: '', label: 'Select a space' }, ...spaces.map(item => ({ value: item.space_id, label: item.space_id }))]} /></Field>
          <Button disabled={!listed || !canMaintain} onClick={() => { if (listed && canMaintain) location.hash = `#/spaces/${encodeURIComponent(space)}/maintenance`; }}>Open maintenance</Button></div>
      </Card> : null}
  </section>;
}
