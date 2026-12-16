import React, { Component, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { HitInput } from './HitInput.jsx';
import {
  ArrowClockwiseIcon, ArrowDownIcon, ArrowsMergeRightIcon, ArrowUpIcon, Badge, Banner, Button, CheckCircleIcon, Checkbox, CheckboxGroup,
  ColumnsIcon, Collapsible, CopyIcon, Dialog, DialogClose, EmptyState, Field, FilterBar, Icon, Input, InputGroup, Kbd, Link, Lozenge,
  MagnifyingGlassIcon, PlusIcon, Popover, Progress, Radio, RadioGroup, Select, SelectionBar, Spinner, Table, TableBody, TableCell, TableHead, TableHeader,
  TableRow, Textarea, Tooltip, TruncatedText,
} from '@lesur-ai/hivemind-ui';
import { CreatedBy, Loading, spaceAccessLevel, text } from './space-primitives.jsx';
export { SpacePerson } from './space-primitives.jsx';
import { OntologyCreation } from './OntologyView.jsx';
import { AccessSetup, accessLevelLabel, AgentSetup, inheritedAccess, memoryReview, MemorySetup, RulesSetup, useSpaceSetupOptions, writeSpaceSetupGrant } from './SpaceSetup.jsx';
import { uuid4 } from './requestId.js';
import { ArchiveImport, BackupRestore } from './BackupsView.jsx';

// #1197 recovery: the Spaces controller (views-spaces.js) supplies a copied,
// frozen snapshot. Reads, timers, permissions, the create/recovery modal and
// the consolidation launcher stay with it; controls keep its data-action hooks.
// #1429: a full-height list whose table alone scrolls, read page by page.
export const LOZENGE = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };
export { Loading, text };

// The shared timestamp formatter: browser-local text, offset and exact title.
export function Time({ value, empty = '—' }) {
  const stamp = value ? window.fmtTimestamp(String(value)) : null;
  if (!stamp || !stamp.text) return <span className="hm-space-muted">{empty}</span>;
  return <span className="hm-space-time" title={stamp.title}>{[stamp.text, stamp.zone].filter(Boolean).join(' ')}</span>;
}

// A region that cannot be built never takes the shell or the other regions
// down with it (as on the Dashboard); the next snapshot retries it.
export class RegionBoundary extends Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidUpdate(previous) {
    if (previous.reset !== this.props.reset && this.state.failed) this.setState({ failed: false });
  }
  render() {
    return this.state.failed
      ? <Banner status="danger" title="This section could not be built">Refresh to try again. The other sections are unaffected.</Banner>
      : this.props.children;
  }
}

export function CopyButton({ value, label }) {
  return <Button variant="ghost" size="icon-sm" data-action="copy-value"
    data-value={JSON.stringify(text(value))} aria-label={`Copy ${text(label ?? value)}`}><Icon icon={CopyIcon} /></Button>;
}


// One fact per cell. Only the server's sorts (#1427, #1448) are offered on headers.
// #2810: no Owner column; "Created by" is read-only, never sorted, filtered or searched.
const COLUMNS = [
  { key: 'space', label: 'Space', sort: 'name', locked: true },
  { key: 'description', label: 'Description' },
  { key: 'createdBy', label: 'Created by' },
  { key: 'notes', align: 'end', label: 'Short-term memory', sort: 'short' },
  { key: 'files', align: 'end', label: 'Mid-term memory', sort: 'mid' },
  { key: 'vault', align: 'end', label: 'Memory Vault' },
  { key: 'long', align: 'end', label: 'Documents', sort: 'long' },
  { key: 'consolidation', label: 'Consolidation' },
  { key: 'last', label: 'Last consolidated', sort: 'last_consolidation' },
  { key: 'created', label: 'Created', sort: 'created_at', hidden: true },
];
const PRIVILEGE_COLUMN = { key: 'privilege', label: 'Privilege' };
const PRIVILEGE_LABEL = { read: 'Read', write: 'Read + write', manage: 'Manage' };
const TOGGLEABLE = COLUMNS.filter(column => !column.locked).map(column => column.key);
const DEFAULT_SHOWN = COLUMNS.filter(column => !column.hidden).map(column => column.key);
// Visible columns are a per-browser convenience: any unreadable, unknown or
// unavailable value falls back to the default set.
const LEGACY_COLUMNS_KEY = 'hivemind.portal.spaces.columns';
export const COLUMNS_KEY = 'hivemind.portal.spaces.columns.v2';
export function readColumns() {
  try {
    // A choice saved before #2810 may still name the removed Owner column.
    const saved = localStorage.getItem(COLUMNS_KEY);
    const value = JSON.parse(saved ?? localStorage.getItem(LEGACY_COLUMNS_KEY))?.filter?.(key => key !== 'owner');
    if (Array.isArray(value) && value.every(key => TOGGLEABLE.includes(key))) {
      return ['space', ...new Set(saved === null ? [...value, 'vault'] : value)];
    }
  } catch (_) { /* storage unavailable or invalid */ }
  return DEFAULT_SHOWN;
}
function writeColumns(shown) {
  try { localStorage.setItem(COLUMNS_KEY, JSON.stringify(shown.filter(key => key !== 'space'))); } catch (_) { /* session only */ }
}

const count = value => value == null ? '—' : Number(value).toLocaleString('en');
// #1449: the server's consolidation statuses (#1448), in its fixed order.
const STATUSES = [['running', 'Running'], ['queued', 'Queued'], ['failed', 'Failed'], ['partial', 'Partial'],
  ['completed', 'Completed'], ['no_recent_history', 'No recent history'], ['unavailable', 'Unavailable']];

// Recent moments read as a distance (as in Linear and the validated mock); the
// exact browser-local time stays in the title.
function Ago({ value, empty }) {
  const stamp = value ? window.fmtTimestamp(String(value)) : null;
  const at = value ? Date.parse(String(value)) : NaN;
  if (!stamp || !stamp.text || !Number.isFinite(at)) return <span className="hm-space-muted">{empty}</span>;
  const minutes = Math.max(0, Math.round((Date.now() - at) / 60000)), hours = Math.round(minutes / 60), days = Math.round(minutes / 1440);
  const label = minutes < 1 ? 'Just now' : minutes < 60 ? `${minutes} min ago` : hours < 24 ? `${hours} h ago`
    : days === 1 ? 'Yesterday' : days < 31 ? `${days} days ago` : stamp.text.slice(0, 10);
  return <time dateTime={String(value)} title={stamp.title}>{label}</time>;
}

function DateOnly({ value }) {
  const stamp = value ? window.fmtTimestamp(String(value)) : null;
  if (!stamp || !stamp.text) return <span className="hm-space-muted">—</span>;
  return <time dateTime={String(value)} title={stamp.title}>{stamp.text.slice(0, 10)}</time>;
}

function CountCell({ reading, vault = false }) {
  const title = reading.asOf ? `As of ${window.fmtTimestamp(reading.asOf).title}` : undefined;
  const state = vault ? { 'data-vault-state': reading.state } : { 'data-long-state': reading.state };
  if (reading.state === 'known' && reading.documents > 0) {
    const value = count(reading.documents);
    const label = vault ? `${value} ${reading.documents === 1 ? 'capture' : 'captures'}` : value;
    return <span title={title} {...state}>{label}</span>;
  }
  const empty = reading.state === 'not_connected' || (reading.state === 'known' && reading.documents === 0);
  const label = empty ? (vault ? 'No captures yet' : 'No documents yet')
    : reading.state === 'unknown' ? 'Unknown' : 'Unavailable';
  return <span className="hm-space-muted" title={title} {...state}>{label}</span>;
}

function Activity({ row }) {
  const activity = row.activity;
  return <span className="hm-spaces-activity">
    <Lozenge status={LOZENGE[activity.severity] || 'neutral'} size="lg" weight="regular">{text(activity.label)}</Lozenge>
    {row.percent != null
      ? <Progress variant="compact" label={`Consolidation progress of ${row.id}`} value={row.percent} />
      : null}
  </span>;
}

// #1446: a row's checkbox leads the frozen columns. Its 44px pointer region is
// the transparent padding around the catalogue box.
export function TablePick({ label, checked, indeterminate, onChange, disabled }) {
  return <span className="hm-spaces-pick" data-hit-region=""
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      // The padding is the checkbox's pointer region, not the row: it must not open the Space.
      event.stopPropagation();
      event.currentTarget.querySelector('[data-slot="checkbox"]')?.click();
    }}>
    <Checkbox label={<span className="hm-shell-sr">{label}</span>} checked={checked} indeterminate={indeterminate} onCheckedChange={onChange} disabled={disabled} />
  </span>;
}

// The Space column stays frozen at the start, after the selection column when
// there is one (the DS Table pins it and shows its edge once rows scroll under).
const spacePin = s => ({ pinned: 'start', pinnedOffset: s.canConsolidate ? 'var(--hm-spaces-pick-width)' : undefined });

function Cell({ column, row, snapshot: s }) {
  switch (column.key) {
  case 'space':
    // The name reads as the row's title; the whole row opens the Space.
    return <TableCell {...spacePin(s)}><span className="hm-spaces-name" title={row.id}>{row.name}</span></TableCell>;
  case 'privilege': {
    const level = spaceAccessLevel(row.sessionActions);
    return <TableCell>{level ? <Badge color={level === 'manage' ? 'blue' : 'gray'}>{PRIVILEGE_LABEL[level]}</Badge>
      : <Lozenge status="neutral" weight="regular">Unknown</Lozenge>}</TableCell>;
  }
  case 'description':
    return <TableCell data-spaces-description="">{row.metadataUnavailable ? <span className="hm-spaces-description hm-space-muted">Space details unavailable</span> : row.description ? <TruncatedText className="hm-spaces-description">{row.description}</TruncatedText>
      : <span className="hm-spaces-description hm-space-muted">No description</span>}</TableCell>;
  case 'createdBy':
    return <TableCell data-spaces-created-by="">{row.metadataUnavailable ? <span className="hm-space-muted">Unavailable</span>
      : <CreatedBy value={row.createdBy} />}</TableCell>;
  case 'notes': return <TableCell align={column.align}>{count(row.notes)}</TableCell>;
  case 'files': return <TableCell align={column.align}>{count(row.files)}</TableCell>;
  case 'vault': return <TableCell align={column.align}><CountCell reading={row.vault} vault /></TableCell>;
  case 'long': return <TableCell align={column.align}><CountCell reading={row.long} /></TableCell>;
  case 'consolidation':
    return <TableCell data-space={row.id}>
      {s.readOnly
        ? <span data-spaces-activity=""><Activity row={row} /></span>
        : <a href={`#/consolidation/${encodeURIComponent(row.id)}`} data-spaces-activity="" className="hm-spaces-activity-link"><Activity row={row} /></a>}
    </TableCell>;
  case 'last': return <TableCell><Ago value={row.lastConsolidation} empty={row.metadataUnavailable ? 'Unavailable' : 'Never'} /></TableCell>;
  case 'created': return <TableCell><DateOnly value={row.createdAt} /></TableCell>;
  default: return null;
  }
}

function Row({ row, columns, view }) {
  const s = view.snapshot;
  const selected = s.selected.includes(row.id);
  // A click or Enter anywhere on the row opens the Space; the DS leaves the
  // row's own controls (checkbox, Consolidation link, action button) alone.
  return <TableRow selected={selected} data-space-row={row.id} aria-label={`Open ${row.name}`}
    onActivate={() => { window.location.hash = `#/spaces/${encodeURIComponent(row.id)}`; }}>
    {s.canConsolidate ? <TableCell data-row-select="" pinned="start">
      {row.canConsolidate ? <TablePick label={`Select ${row.name}`} checked={selected} onChange={on => view.select(row.id, on)} /> : null}
    </TableCell> : null}
    {columns.map(column => <Cell key={column.key} column={column} row={row} snapshot={s} />)}
    {s.canConsolidate ? <TableCell data-row-actions="" pinned="end">
      {/* Icon only until the DS has a table-sized text button (the DS Consolidate glyph). */}
      {row.canConsolidate ? <Tooltip content="Consolidate" trigger={<Button variant="ghost" size="icon-sm" data-action="spaces-start-consolidation"
        data-space={row.id} aria-label={`Consolidate ${row.name}`}><Icon icon={ArrowsMergeRightIcon} /></Button>} /> : null}
    </TableCell> : null}
  </TableRow>;
}

function SortHead({ column, view }) {
  const s = view.snapshot;
  const active = column.sort && s.sort === column.sort;
  const pin = column.key === 'space' ? spacePin(s) : {};
  if (!column.sort) return <TableHead {...pin} align={column.align}>{column.label}</TableHead>;
  return <TableHead {...pin} align={column.align} aria-sort={active ? (s.order === 'desc' ? 'descending' : 'ascending') : undefined}>
    <button type="button" className="hm-spaces-sort" data-sort={column.sort} onClick={() => view.setSort(column.sort)}>
      {column.label}
      {/* The active direction stays shown; other sortable columns hint on hover and focus. */}
      <Icon icon={active && s.order === 'desc' ? ArrowDownIcon : ArrowUpIcon} size="sm" data-sort-hint={active ? undefined : ''} />
    </button>
  </TableHead>;
}

// The last row reports the list: loading the next page, its error, or the end.
function ListEnd({ view, span, sentinel }) {
  const s = view.snapshot;
  let body;
  if (s.pageError) {
    body = <Banner status="danger" title="Couldn't load more spaces"
      actions={<Button variant="secondary" size="sm" onClick={() => view.retryMore()}>Retry</Button>}>
      <p className="hm-space-server">{s.pageError}</p>
    </Banner>;
  } else if (s.hasMore) body = <span className="hm-spaces-end"><Spinner decorative size="sm" />Loading more spaces…</span>;
  else body = <span className="hm-spaces-end hm-space-muted">{s.loaded === 1 ? '1 space loaded' : `All ${count(s.loaded)} spaces loaded`}</span>;
  return <TableRow data-spaces-end="">
    <TableCell colSpan={span}><div ref={sentinel} className="hm-spaces-end-cell">{body}</div></TableCell>
  </TableRow>;
}

function List({ view, columns }) {
  const s = view.snapshot;
  const sentinel = useRef(null);
  const latest = useRef(view);
  latest.current = view;
  useEffect(() => {
    const target = sentinel.current, root = target?.closest('[data-slot="table-container"]');
    if (!target || !root || !s.hasMore || s.pageError || s.loadingMore || typeof IntersectionObserver !== 'function') return undefined;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) latest.current.loadMore();
    }, { root, rootMargin: '200px' });
    observer.observe(target);
    return () => observer.disconnect();
  }, [s.listId, s.loaded, s.hasMore, s.pageError, s.loadingMore]);
  const span = columns.length + (s.canConsolidate ? 2 : 0);
  return <Table aria-label="Spaces" aria-busy={s.resetting || undefined} density="compact" surface="raised" stickyHeader>
    <TableHeader><TableRow>
      {s.canConsolidate ? <TableHead data-row-select="" pinned="start">
        <TablePick label="Select all loaded spaces" checked={s.selected.length === s.selectableCount}
          indeterminate={s.selected.length > 0 && s.selected.length < s.selectableCount} onChange={on => view.selectAll(on)} />
      </TableHead> : null}
      {columns.map(column => <SortHead key={column.key} column={column} view={view} />)}
      {s.canConsolidate ? <TableHead data-row-actions="" pinned="end">Action</TableHead> : null}
    </TableRow></TableHeader>
    <TableBody>
      {s.rows.map(row => <Row key={row.id} row={row} columns={columns} view={view} />)}
      <ListEnd view={view} span={span} sentinel={sentinel} />
    </TableBody>
  </Table>;
}

function Body({ view, columns }) {
  const s = view.snapshot;
  if (s.status === 'loading') return <Loading>Loading spaces…</Loading>;
  if (s.status === 'error') {
    return <Banner status="danger" title="Couldn't load spaces" actions={<Button variant="secondary" size="sm" data-action="spaces-refresh">Retry</Button>}>
      {s.message ? <p className="hm-space-server">{s.message}</p> : null}
    </Banner>;
  }
  if (!s.rows.length) {
    const filtered = !!(s.listQuery || s.statuses.length || s.matchNone);
    return <EmptyState headingLevel={2} title={filtered ? 'No spaces match your search' : 'No spaces yet'}
      description={filtered ? 'Try a different name or description, or clear the filters.' : s.canCreate ? 'Create your first space to get started.' : 'A manager can create the first space.'}
      actions={!filtered && s.canCreate ? <Button variant="primary" size="sm" data-action="spaces-open-create">Create space</Button> : null} />;
  }
  return <List view={view} columns={columns} />;
}

function Search({ view }) {
  const input = useRef(null);
  // "/" focuses the search from anywhere on the page except another field.
  useEffect(() => {
    function onKey(event) {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey || event.defaultPrevented) return;
      const target = event.target;
      if (target instanceof Element && target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [role="dialog"]')) return;
      event.preventDefault();
      input.current?.focus();
    }
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);
  return <div className="hm-spaces-search" data-hit-region=""
    onMouseDown={event => { if (event.target === event.currentTarget) { event.preventDefault(); input.current?.focus(); } }}>
    <InputGroup start={<Icon icon={MagnifyingGlassIcon} />} end={<Kbd aria-label="Shortcut: slash">/</Kbd>}>
      <Input ref={input} id="spacesSearch" size="sm" type="search" aria-label="Search spaces" placeholder="Search"
        autoComplete="off" value={view.snapshot.query} onChange={event => view.search(event.target.value)} />
    </InputGroup>
  </div>;
}

// Badge hue of each consolidation status in the FilterBar list and chips.
const STATUS_COLORS = { running: 'blue', queued: 'yellow', failed: 'red', partial: 'orange', completed: 'green',
  no_recent_history: 'gray', unavailable: 'gray' };
// The DS FilterBar (DS#99) holds the conditions; the list applies them on the
// server (#1449). Only "is" is offered until space_list supports the other
// operators (space.css hides the operator segment). Conditions on the same
// field all apply, so their values intersect. Conditions still waiting for a
// value do not filter.
function serverFilter(conditions, field) {
  let values = null;
  for (const condition of conditions) {
    if (condition.field !== field || condition.operator !== 'is' || !condition.values.length) continue;
    values = values ? values.filter(value => condition.values.includes(value)) : [...condition.values];
  }
  return values;
}

function Filters({ view }) {
  const s = view.snapshot;
  const [conditions, setConditions] = useState(() => [
    ...(s.statuses.length ? [{ id: 'consolidation', field: 'consolidation', operator: 'is', values: [...s.statuses] }] : []),
  ]);
  const fields = [
    { id: 'consolidation', label: 'Consolidation', icon: CheckCircleIcon, selection: 'multiple',
      options: STATUSES.map(([status, label]) => ({ value: status, label, color: STATUS_COLORS[status] })) },
  ];
  function change(next) {
    const conditionsIs = next.map(condition => ({ ...condition, operator: 'is' }));
    const statusValues = serverFilter(conditionsIs, 'consolidation');
    setConditions(conditionsIs);
    // Contradictory intersections are represented explicitly by match_none.
    view.setFilters(statusValues || [], statusValues?.length === 0);
  }
  return <div className="hm-spaces-filterbar" id="spacesFilters">
    <FilterBar aria-label="Filter spaces" fields={fields} value={conditions} onValueChange={change} />
  </div>;
}

function DisplayMenu({ shown, onChange }) {
  const trigger = <Button variant="ghost" size="icon-sm" id="spacesDisplayBtn" aria-label="Display options"><Icon icon={ColumnsIcon} /></Button>;
  return <Popover trigger={trigger} title="Display" align="end" tooltip="Columns">
    <div className="hm-spaces-menu">
      <CheckboxGroup label="Columns" value={shown} onValueChange={values => onChange(['space', ...values.filter(key => key !== 'space')])}>
        {COLUMNS.map(column => <Checkbox key={column.key} value={column.key} label={column.label} disabled={column.locked} />)}
      </CheckboxGroup>
    </div>
  </Popover>;
}

function Freshness({ snapshot: s }) {
  let message;
  if (s.updatedAt) {
    message = <>Consolidation updated <Time value={s.updatedAt} />. {s.queueError ? 'Update failed — showing last successful data.' : 'Refreshes every 60 s while shown jobs are active.'}{s.liveStopped ? ' Automatic refresh stopped; use Refresh to try again.' : ''}</>;
  } else message = s.queueError ? 'Consolidation data unavailable. Refresh to try again.' : 'Loading consolidation data…';
  return <p id="spacesFreshness" className="hm-space-muted" data-stale={String(s.queueError)} role="status">{message}</p>;
}

// #1446: the DS SelectionBar sits under the toolbar, where it is seen at once;
// it slides out from under it and folds back when the selection clears.
function Selection({ view }) {
  const s = view.snapshot;
  const n = s.canConsolidate ? s.selected.length : 0, over = n > s.batchMax;
  return <SelectionBar count={n} label="Selected spaces" onClear={() => view.selectAll(false)}
    message={over ? <span id="spacesSelectionLimit" className="hm-space-warning">{`${s.batchMax} max per batch`}</span> : undefined}>
    <Button variant="primary" size="sm" disabled={over} aria-describedby={over ? 'spacesSelectionLimit' : undefined}
      onClick={() => view.openBatch()}><Icon icon={ArrowsMergeRightIcon} />Consolidate</Button>
  </SelectionBar>;
}

const OUTCOMES = {
  pending: ['neutral', 'Waiting'],
  running: ['success', 'Started'],
  queued: ['information', 'Queued'],
  already: ['neutral', 'Already active'],
  refused: ['danger', 'Refused'],
  unknown: ['warning', 'Unknown'],
  not_sent: ['neutral', 'Not sent'],
};
const plural = n => n === 1 ? '1 space' : `${count(n)} spaces`;

function BatchDialog({ view }) {
  const s = view.snapshot, batch = s.batch;
  if (!batch) return null;
  const n = batch.items.length, confirming = batch.phase === 'confirm', done = batch.phase === 'done';
  const tally = key => batch.items.filter(item => key.includes(item.outcome)).length;
  const accepted = tally(['running', 'queued']);
  const summary = [[accepted, 'accepted'], [tally(['already']), 'already active'],
    [tally(['refused', 'not_sent']), 'not started'], [tally(['unknown']), 'unknown']]
    .filter(([total]) => total > 0).map(([total, label]) => `${count(total)} ${label}`).join(' · ');
  const title = confirming ? `Consolidate ${plural(n)}` : done ? 'Consolidation results' : `Starting ${plural(n)}…`;
  const description = confirming
    ? 'Requests are sent one at a time. Spaces with active jobs are skipped.'
    : done ? `${summary}.${accepted ? ' Completion is tracked separately.' : ''}`
      : 'Keep this page open while requests are sent. Completion is tracked separately.';
  const footer = confirming
    ? <><DialogClose>Cancel</DialogClose><Button variant="primary" onClick={() => view.runBatch()}>{`Consolidate ${plural(n)}`}</Button></>
    : <DialogClose disabled={!done}>{done ? 'Close' : 'Working…'}</DialogClose>;
  return <Dialog open title={title} description={description} footer={footer}
    onOpenChange={open => { if (!open) view.closeBatch(); }}>
    <div id="spacesBatch" className="hm-spaces-batch">
      {confirming ? <Field label="Notes to consolidate"
        description={s.canManage ? (batch.scope === 'all' ? 'All agents’ notes in each listed space.' : 'Only your own notes in each listed space.') : 'All agents requires manage or admin permission.'}>
        <Select name="batch-scope" value={batch.scope} options={[...(s.canChooseMine ? [{ value: 'mine', label: 'My notes' }] : []), { value: 'all', label: 'All agents', disabled: !s.canManage }]}
          onValueChange={value => { if (value !== null) view.setBatchScope(value); }} />
      </Field> : null}
      {batch.error ? <Banner status="danger" title="Nothing was started" announce>{batch.error}</Banner> : null}
      <p role="status" className="hm-shell-sr">{done ? description : ''}</p>
      <Table className="hm-spaces-batch-table" aria-label={confirming ? 'Spaces to consolidate' : 'Result per space'}
        density="compact" surface="raised" stickyHeader tabIndex={0}>
        <TableHeader><TableRow>
          <TableHead>Space</TableHead>
          {confirming ? null : <TableHead data-batch-status="" align="end">Status</TableHead>}
        </TableRow></TableHeader>
        <TableBody>{batch.items.map(item => {
          const [status, label] = OUTCOMES[item.outcome] || OUTCOMES.pending;
          // The dialog describes acceptance once. Keep per-space details for exceptions.
          const detail = !confirming && ['refused', 'unknown', 'not_sent'].includes(item.outcome) ? item.message : '';
          return <TableRow key={item.id} data-batch-space={item.id} data-outcome={confirming ? undefined : item.outcome}>
            <TableCell>
              <TruncatedText>{item.id}</TruncatedText>
              {detail ? <p className="hm-space-muted hm-spaces-batch-detail">{detail}</p> : null}
            </TableCell>
            {confirming ? null : <TableCell align="end">
              <Lozenge status={status}>{label}</Lozenge>
              {item.outcome === 'unknown' ? <div><span className="hm-hit">
                <Link href={`#/spaces/${encodeURIComponent(item.id)}/consolidation`}>View jobs</Link>
              </span></div> : null}
            </TableCell>}
          </TableRow>;
        })}</TableBody>
      </Table>
    </div>
  </Dialog>;
}

// #1876: the one Create space dialog, opened by every Create space control. The
// controller owns every guard and the request; this draws its snapshot. Each
// opening is a new `create.id`, so the typed values never outlive their dialog.
function RecoveryNotice({ recovery, error }) {
  return <>
    <Banner status="danger" title="Recovery required" announce>
      <p className="hm-space-server">{recovery.message}</p>
      <p><strong>{recovery.retrySafe ? 'Identical manual retry is permitted; no automatic retry was made.' : 'Admin recovery required. Retry is disabled here; follow recovery.action.'}</strong></p>
      <p><strong>recovery.retry_safe:</strong> <code>{recovery.retrySafeText}</code></p>
      <p><strong>recovery.action:</strong> {recovery.action}</p>
      {recovery.grantRecoveryIsCliOnly ? <p><strong>Grant-recovery retry is MCP/CLI-only. This console never sends recover_access_grants.</strong></p> : null}
      <p><strong>No automatic cleanup or rollback was performed.</strong></p>
    </Banner>
    {error ? <Banner status="warning" title="Retry not completed" announce><p className="hm-space-server">{error}</p></Banner> : null}
  </>;
}

function AttemptSummary({ attempt }) {
  const rows = [['Space ID', attempt.spaceId], ['Display name', attempt.displayName || attempt.spaceId], ['Description', attempt.description || 'None'],
    ['Rules', attempt.rulesLength ? `${count(attempt.rulesLength)} characters` : 'Default template'], ['Ontology', attempt.ontology]];
  return <dl className="hm-spaces-create-attempt" aria-label="Values sent">
    {rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}

function ontologyLabel(ontology) {
  if (ontology.custom) return 'Private definition';
  if (ontology.selected === 'auto') return 'Automatic';
  return ontology.catalog?.find(item => item.name === ontology.selected)?.title || ontology.selected;
}

const creationSteps = ['Details', 'Rules', 'Consolidation', 'Compaction', 'Ontology', 'My agents', 'Access'];
// #3314: one sentence, shown on the Access step and in the review summary when the
// wizard runs without the My agents step.
const noAgentsYet = 'No agents connected yet. Once you connect one, you can give it access from the space’s Access tab.';
const positiveInteger = value => /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) > 0;
const suggestedSlug = name => name.normalize('NFKD').replace(/\p{Mark}/gu, '').toLowerCase()
  .replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 64).replace(/-$/, '');

function CreateSpaceForm({ view, create }) {
  const [values, setValues] = useState({ spaceId: '', displayName: '', description: '', rules: '',
    rule: 'Instance default', ruleMode: 'catalog', rulePreview: null, customRules: '', shortMode: 'default', short: '',
    midMode: 'default', mid: '', archive: 'default', agentMode: 'none', agentIds: [], agentLevel: 'read', recipients: [] });
  const [position, setPosition] = useState(0);
  const [validation, setValidation] = useState('');
  const [slugEdited, setSlugEdited] = useState(false);
  // #2118: an operator may start the space from a complete archive or, once the
  // original space is deleted, from one of its backups (R1, PD decision).
  const [source, setSource] = useState('empty');
  const [importing, setImporting] = useState(false);
  const [imported, setImported] = useState({ ready: false, accepted: false });
  const alternate = create.canImport && source !== 'empty' && !create.created && !create.recovery ? source : null;
  const archive = alternate === 'archive';
  const idInput = useRef(null), nameInput = useRef(null), region = useRef(null), previous = useRef(null), heading = useRef(null);
  const pending = create.phase === 'pending' || importing, recovery = create.recovery;
  // #3314: the zero-agent flow decision is read once per opening, from the space-less
  // setup inventory, and frozen: the step total never changes during one pass. An
  // unreadable inventory keeps today's seven-step flow.
  const setupForm = create.browser && !create.created && !create.recovery && !alternate;
  const [agentFlow, setAgentFlow] = useState(null); // null while unknown, then 'zero', 'some' or 'unreadable'
  // R1-F3: once the pass's decision is frozen, a later re-entry into the setup form (Start from
  // switched away and back) must not fetch the inventory again.
  const flow = useSpaceSetupOptions('', setupForm && agentFlow === null);
  useEffect(() => {
    if (agentFlow || !setupForm) return;
    if (flow.options) setAgentFlow(flow.options.agents.length ? 'some' : 'zero');
    else if (flow.error) setAgentFlow('unreadable');
  }, [agentFlow, setupForm, flow.options, flow.error]);
  const zeroAgents = agentFlow === 'zero';
  const gating = setupForm && agentFlow === null;
  const steps = alternate ? [0] : create.browser ? zeroAgents ? [0, 1, 2, 3, 4, 6] : [0, 1, 2, 3, 4, 5, 6] : [0, 1, 4];
  const step = steps[position];
  const last = position === steps.length - 1;
  const update = patch => { setValidation(''); setValues(current => ({ ...current, ...patch })); };
  const set = key => event => update({ [key]: event.target.value });
  const { ontology, limits } = create;
  const settings = useSpaceSetupOptions(values.spaceId.trim(), create.browser && position > 0 && !create.created);
  const agents = settings.options?.agents || [];
  const selectedAgents = values.agentMode === 'none' ? [] : values.agentMode === 'all' ? agents
    : agents.filter(agent => values.agentIds.includes(agent.id));
  const selectedGrants = [...selectedAgents.map(agent => ({ ...agent, level: values.agentLevel })), ...values.recipients];
  const shortThreshold = values.shortMode === 'off' ? 0 : values.shortMode === 'custom' ? Number(values.short) : 'default';
  const midThreshold = values.midMode === 'custom' ? Number(values.mid) : 'default';
  const blocked = step === 1 && (values.ruleMode === 'catalog' || values.rulePreview)
    || step === 4 && (ontology.catalogOpen || ontology.busy)
    || create.browser && [2, 3, 5, 6].includes(step) && !settings.options;
  // Focus goes to the first field, then back to the control that opened the dialog.
  useLayoutEffect(() => {
    previous.current = document.activeElement;
    const frame = requestAnimationFrame(() => nameInput.current?.focus());
    return () => {
      cancelAnimationFrame(frame);
      const back = () => {
        const target = previous.current?.isConnected ? previous.current : document.querySelector('#spacesPage [data-action="spaces-open-create"]');
        target?.focus();
      };
      back();
      setTimeout(back, 0);
    };
  }, []);
  useEffect(() => { if (create.idError) { setPosition(0); idInput.current?.focus(); } }, [create.idError]);
  useLayoutEffect(() => {
    if (gating) return;
    if (position > 0) heading.current?.focus();
    else (alternate ? idInput : nameInput).current?.focus();
  }, [position, alternate, gating]);
  useEffect(() => {
    if (create.phase === 'recovery' || create.phase === 'created') region.current?.focus();
  }, [create.phase]);
  const back = () => { setValidation(''); setPosition(position - 1); };
  const submit = event => {
    event.preventDefault();
    if (pending || blocked || gating) return;
    if (step === 0 && !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(values.spaceId.trim())) {
      setValidation('Use lowercase letters, digits and single hyphens.'); idInput.current?.focus(); return;
    }
    if (step === 2 && values.shortMode === 'custom' && !positiveInteger(values.short)) {
      setValidation('Enter a whole number of notes of at least 1.'); return;
    }
    if (step === 3 && values.midMode === 'custom' && !positiveInteger(values.mid)) {
      setValidation('Enter a whole number of bytes of at least 1.'); return;
    }
    if (step === 5 && values.agentMode !== 'none' && (!selectedAgents.length
        || values.agentMode === 'selected' && selectedAgents.length !== values.agentIds.length)) {
      setValidation('Choose available agents or select No agents.'); return;
    }
    if (!last) { setPosition(position + 1); return; }
    view.submitCreate(create.id, { ...values, shortThreshold, midThreshold,
      grants: selectedGrants.map(grant => ({ ...grant, requestId: uuid4() })) }, writeSpaceSetupGrant);
  };
  // Escape reaches every open dialog: while another one covers this (the step-up prompt),
  // it answers that one only, so the typed values are not lost with it. A closed legacy
  // modal keeps its hidden dialog node: only a dialog that is actually shown covers this one.
  const requestClose = () => {
    const mine = region.current?.closest('[role="dialog"]');
    const shown = other => other.getClientRects().length > 0 && !other.closest('[hidden], [inert], [aria-hidden="true"]');
    const covered = [...document.querySelectorAll('[role="dialog"]')].some(other => other !== mine && !mine?.contains(other) && shown(other));
    if (!covered && !importing) view.closeCreate(create.id, imported.accepted);
  };
  const startFrom = create.canImport ? <RadioGroup label="Start from" value={source} disabled={pending || imported.accepted} orientation="horizontal"
    onValueChange={value => { setValidation(''); setSource(value); setImported({ ready: false, accepted: false }); setPosition(0); }}>
    <Radio value="empty" label="An empty space" description="Set up memory, ontology and access step by step." />
    <Radio value="archive" label="A complete archive" description="Restore an archived space as a new space." />
    <Radio value="backup" label={create.browser ? 'Archive import status' : 'A backup of a deleted space'}
      description={create.browser ? 'Find an archive import by its original space ID.' : 'Restore a deleted space from one of its backups.'} />
  </RadioGroup> : null;
  const footer = alternate
    ? <><DialogClose disabled={importing}>{imported.accepted ? 'Close' : 'Cancel'}</DialogClose>
      {imported.accepted || create.browser && !archive ? null : <Button variant="primary" type="submit" form={archive ? 'hmImportArchive' : 'hmRestoreBackup'} disabled={importing || !imported.ready}>
        {importing ? (archive ? 'Importing…' : 'Restoring…') : archive ? 'Import archive' : 'Restore space'}</Button>}</>
    : create.created
    ? <><DialogClose disabled={pending}>Close</DialogClose>
      <Button variant="primary" disabled={pending} onClick={() => view.retryCreate(create.id, writeSpaceSetupGrant)}>
        {pending ? 'Applying setup…' : 'Resume setup'}</Button></>
    : recovery
    ? <><DialogClose disabled={pending}>Close</DialogClose>
      {recovery.retrySafe
        ? <Button variant="primary" disabled={pending} onClick={() => view.retryCreate(create.id)}>{pending ? 'Retrying…' : 'Retry with the same values'}</Button>
        : <Button variant="primary" disabled aria-disabled="true">Admin recovery required</Button>}</>
    : <><DialogClose disabled={pending}>Cancel</DialogClose>
      {position > 0 && <Button type="button" disabled={pending} onClick={back}>Back</Button>}
      <Button variant="primary" type="submit" form="hmCreateSpace" disabled={pending || !!blocked || gating}>
        {pending ? 'Creating…' : last ? 'Create space' : 'Continue'}</Button></>;
  const theme = document.documentElement.getAttribute('data-hm-theme') || undefined;
  return <Dialog open title="Create space" size="lg"
    description={create.created ? 'Review the settings and access applied to the new space.'
      : recovery ? 'The server reported that creation is incomplete.'
      : archive ? 'Import a complete archive as a new space.' : alternate ? (create.browser ? 'Check an archive import.' : 'Restore a deleted space from one of its backups.') : create.local ? 'Name the space, then choose its rules and ontology.' : 'Configure memory and access for this space.'}
    footer={footer} onOpenChange={next => { if (!next) requestClose(); }}>
    {create.created ? <div ref={region} tabIndex={-1} className="hm-spaces-create" aria-busy={pending || undefined}>
      <Banner status={create.error ? 'warning' : 'information'} title={`Space created · ${create.created.spaceId}`} announce>
        {create.error || 'Applying memory policy and access grants.'}
      </Banner>
      <dl className="hm-spaces-create-attempt" aria-label="Setup results">
        <div><dt>SHORT → MID</dt><dd>{create.created.shortDone ? 'Configured' : 'Pending'}</dd></div>
        {create.created.results.map((grant, index) => <div key={index}><dt>{grant.name}</dt>
          <dd>{grant.status === 'committed' ? 'Granted' : grant.error || 'Pending'}</dd></div>)}
      </dl>
    </div> : recovery ? <div ref={region} tabIndex={-1} className="hm-spaces-create" data-recovery-required="true" aria-busy={pending || undefined}>
      <RecoveryNotice recovery={recovery} error={create.error} />
      {create.attempt ? <AttemptSummary attempt={create.attempt} /> : null}
    </div> : alternate ? <div ref={region} className="hm-spaces-create hm-space-setup" data-create-source={alternate}>
      <div className="hm-spaces-create-fields">
        {startFrom}
        {archive ? <ArchiveImport browser={create.browser} spaceId={values.spaceId} onSpaceId={spaceId => update({ spaceId })} idInput={idInput}
          onBusy={setImporting} onState={setImported} InputControl={HitInput} />
          : <BackupRestore browser={create.browser} spaceId={values.spaceId} onSpaceId={spaceId => update({ spaceId })} idInput={idInput}
            onBusy={setImporting} onState={setImported} InputControl={HitInput} />}
      </div>
    </div> : <form ref={region} id="hmCreateSpace" className="hm-spaces-create hm-space-setup" noValidate onSubmit={submit} aria-busy={pending || undefined}>
      {gating && <p className="hm-shell-muted" role="status">Loading space setup…</p>}
      <ol aria-label="Setup steps" className="hm-space-setup-steps" hidden={gating || undefined}>
        {steps.map((number, index) => <li key={number} aria-current={index === position ? 'step' : undefined}>
          <Button type="button" variant={index === position ? 'secondary' : 'ghost'} size="sm" disabled={pending || index > position}
            onClick={() => { setValidation(''); setPosition(index); }}>{index + 1}. {creationSteps[number]}</Button>
        </li>)}
      </ol>
      <div className="hm-spaces-create-fields" inert={pending || undefined} hidden={gating || undefined}>
        <p className="hm-shell-muted">Step {position + 1} of {steps.length}</p>
        <h2 ref={heading} tabIndex={-1}>{creationSteps[step]}</h2>
        {step === 0 && <>
          {startFrom}
          <Field label="Display name" description="Optional. You can change it later in Settings.">
            <HitInput ref={nameInput} value={values.displayName} maxLength={120} onChange={event => {
              const displayName = event.target.value;
              update({ displayName, ...(slugEdited ? {} : { spaceId: suggestedSlug(displayName) }) });
            }} />
          </Field>
          <Field label="Space ID" required error={create.idError || validation || undefined}
            description="Unique slug for links and integrations. Use up to 64 lowercase letters, digits and single hyphens. It stays reserved after deletion.">
            <HitInput ref={idInput} value={values.spaceId} onChange={event => {
              setSlugEdited(Boolean(event.target.value));
              update({ spaceId: event.target.value });
            }} maxLength={64} autoComplete="off" spellCheck={false} />
          </Field>
          <Field label="Description"><HitInput value={values.description} onChange={set('description')} maxLength={limits.description} /></Field>
        </>}
        {step === 1 && <RulesSetup draft={values} update={update} limit={limits.rules} />}
        {[2, 3].includes(step) && <MemorySetup step={step} draft={values} update={update} state={settings} />}
        <div id="csOntologySetup" tabIndex={-1} hidden={step !== 4}><OntologyCreation view={ontology} theme={theme} /></div>
        {step === 5 && <AgentSetup draft={values} update={update} agents={agents} />}
        {step === 6 && <>
          <AccessSetup recipients={values.recipients} onChange={recipients => update({ recipients })} />
          {zeroAgents && <p className="hm-shell-muted">{noAgentsYet}</p>}
          <Collapsible title="Review space settings">
            <dl className="hm-spaces-create-attempt" aria-label="Space settings">
              {[
                ['Space ID', values.spaceId], ['Display name', values.displayName.trim() || values.spaceId],
                ['Rules', values.rule],
                ...memoryReview({ shortThreshold, midThreshold, archive: values.archive, options: settings.options }),
                ['Ontology', ontologyLabel(ontology)],
                ...(zeroAgents ? [['Agent access', noAgentsYet]] : []),
                ...selectedGrants.map(grant => {
                  const inherited = inheritedAccess(grant, selectedGrants);
                  return [grant.name, `${accessLevelLabel(grant.level)}${inherited ? ` · Effective: ${inherited}` : ''}`];
                }),
              ].map(([label, detail], index) => <div key={index}><dt>{label}</dt><dd>{detail}</dd></div>)}
            </dl>
          </Collapsible>
        </>}
      </div>
      {validation && step !== 0 && <Banner status="danger" title={validation} announce />}
      {create.error && <Banner status="danger" title="Space not created" announce><p className="hm-space-server">{create.error}</p></Banner>}
    </form>}
  </Dialog>;
}

function CreateSpaceDialog({ view }) {
  const create = view.snapshot.create;
  return create ? <CreateSpaceForm key={create.id} view={view} create={create} /> : null;
}

export function SpacesView({ view }) {
  const s = view.snapshot;
  const [shown, setShown] = useState(readColumns);
  const wrap = useRef(null);
  // A new list (search, filter, sort, refresh) starts at its top; live
  // updates of the same list keep the reading position.
  useEffect(() => {
    const scroller = wrap.current?.querySelector('[data-slot="table-container"]');
    if (scroller) scroller.scrollTop = 0;
  }, [s.listId]);
  const columns = COLUMNS.filter(column => shown.includes(column.key));
  // The native projection is always visible and independent of column preferences.
  if (s.browserSession) columns.splice(1, 0, PRIVILEGE_COLUMN);
  function changeColumns(next) { setShown(next); writeColumns(next); }
  const loadedText = s.status === 'ok' && s.rows.length ? `${count(s.loaded)} of ${count(s.total)} loaded` : '';
  return <div id="spacesPage" className="hm-spaces" data-spaces-presentation="design-system">
    <header className="hm-spaces-band hm-spaces-title">
      <h1>Spaces</h1>
      {s.allTotal != null ? <span aria-label={`${s.allTotal} spaces`}><Badge>{count(s.allTotal)}</Badge></span> : null}
      <span className="hm-spaces-grow" />
      {s.canCreate ? <Button variant="primary" size="sm" data-action="spaces-open-create"><Icon icon={PlusIcon} />Create space</Button> : null}
    </header>
    <div id="spacesToolbar" className="hm-spaces-band hm-spaces-tools">
      <Search view={view} />
      <Filters view={view} />
      <span className="hm-spaces-grow" />
      <span className="hm-spaces-loaded" role="status" aria-live="polite">{s.resetting ? 'Loading…' : loadedText}</span>
      <Button id="spacesRefreshBtn" variant="ghost" size="sm" data-action="spaces-refresh" disabled={s.refreshing} aria-label="Refresh"
        title="Reload the list. Running jobs also refresh every 60 s."><Icon icon={ArrowClockwiseIcon} /><span className="hm-spaces-refresh-label">Refresh</span></Button>
      <DisplayMenu shown={shown} onChange={changeColumns} />
    </div>
    <Selection view={view} />
    <div id="spacesQueueWarnings" className="hm-spaces-notices">
      {s.notice ? <Banner status="information" title="List restarted">{s.notice}</Banner> : null}
      {s.denied.map((item, index) => <Banner key={`${item.spaceId}:${index}`} status="warning" title="Consolidation queue unavailable">
        <p className="hm-space-server">{`${item.spaceId}: ${item.message}`}</p>
      </Banner>)}
    </div>
    <div id="spacesTableWrap" ref={wrap} className="hm-spaces-table"><Body view={view} columns={columns} /></div>
    {s.rows.length || s.updatedAt || s.queueError ? <footer className="hm-spaces-band hm-spaces-footer"><Freshness snapshot={s} /></footer> : null}
    <BatchDialog view={view} />
    <CreateSpaceDialog view={view} />
  </div>;
}
