import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import {
  ArrowDownIcon, ArrowUpIcon, Banner, Button, EmptyState, FilterBar, Icon, Input, InputGroup, MagnifyingGlassIcon, Spinner, Table, TableBody,
  TableCell, TableHead, TableHeader, TableRow,
} from '@lesur-ai/hivemind-ui';
import { DocumentReader } from './DocumentReader.jsx';
import { LongActions, LongFeedback } from './LongActions.jsx';
import { documentaryActions } from './job-actions.js';
import { Ago, OriginBadge, StatusLozenge } from './parts.jsx';
import {
  PAGE_LIMIT, STATUS_FILTERS, STATUS_LABELS, coverage, formatBytes, hasCriteria, isDefaultSort, nextSort, typeOptions, visibleRows,
} from './documents-model.js';
import './long-documents.css';

const STATUS_COLOR = { succeeded: 'green', running: 'blue', failed: 'red', deprecated: 'gray', cleanup_pending: 'orange' };
const QUERY_DELAY = 300;
// Space V2 mock: Document, Origin, Status, Indexed, Size. Origin is a facet, not a sort.
const COLUMNS = [
  { key: 'name', label: 'Document', sort: 'name' },
  { key: 'origin', label: 'Origin' },
  { key: 'status', label: 'Status', sort: 'status' },
  { key: 'indexed', label: 'Indexed', sort: 'ingested' },
  { key: 'size', label: 'Size', sort: 'size', align: 'end' },
];
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

// DS inputs keep their catalogue height; transparent padding is the 44px pointer region.
function Search({ store, query, label }) {
  const input = useRef(null);
  const [draft, setDraft] = useState(query);
  const applied = useRef(query);
  // An external change (Clear filters, a deep link) replaces what the box shows.
  useEffect(() => {
    if (query !== applied.current) { applied.current = query; setDraft(query); }
  }, [query]);
  useEffect(() => {
    if (draft.trim() === applied.current) return undefined;
    const timer = setTimeout(() => { applied.current = draft.trim(); store.setQuery(draft); }, QUERY_DELAY);
    return () => clearTimeout(timer);
  }, [draft, store]);
  return <div className="hm-ldocs-search" data-hit-region=""
    onMouseDown={event => { if (event.target === event.currentTarget) { event.preventDefault(); input.current?.focus(); } }}>
    <InputGroup start={<Icon icon={MagnifyingGlassIcon} />}>
      <Input ref={input} size="sm" type="search" aria-label={label} placeholder="Search documents" autoComplete="off"
        value={draft} onChange={event => setDraft(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter') { applied.current = draft.trim(); store.setQuery(draft); } }} />
    </InputGroup>
  </div>;
}

function SortHead({ column, sort, store }) {
  if (!column.sort) return <TableHead align={column.align} scope="col">{column.label}</TableHead>;
  const active = sort.key === column.sort;
  return <TableHead align={column.align} scope="col" aria-sort={active ? (sort.order === 'desc' ? 'descending' : 'ascending') : undefined}>
    <button type="button" className="hm-ldocs-sort" onClick={() => store.setSort(nextSort(sort, column.sort))}>
      {column.label}<Icon icon={active && sort.order === 'asc' ? ArrowUpIcon : ArrowDownIcon} size="sm" data-sort-hint={active ? undefined : ''} />
    </button>
  </TableHead>;
}

function Empty({ state, store, filtered, localEmpty }) {
  const clear = <Button variant="secondary" size="sm" onClick={() => store.clearFilters()}>Clear search and filters</Button>;
  if (localEmpty) {
    return <EmptyState headingLevel={3} title="No document matches"
      description={state.more ? 'Try other conditions. Only the documents loaded so far were checked: show more documents to look further.'
        : 'Try other words, or clear the filters.'}
      actions={<>{state.more ? <Button variant="secondary" size="sm" onClick={() => store.loadMore()}>Show more documents</Button> : null}{clear}</>} />;
  }
  if (filtered) {
    return <EmptyState headingLevel={3} title="No document matches" description="Try other words, or clear the filters." actions={clear} />;
  }
  if (state.partial || state.total) {
    return <EmptyState headingLevel={3} title="No documents returned"
      description={state.partial ? 'Some documents may be unavailable, so this is not proof that the catalogue is empty. Refresh to try again.'
        : 'The server reported documents but returned none for this page. Refresh to try again.'}
      actions={<Button variant="secondary" size="sm" onClick={() => { store.refresh().catch(() => {}); }}>Refresh</Button>} />;
  }
  return <EmptyState headingLevel={3} title="No LONG documents yet" description="Documents appear after the first LONG indexing." />;
}

/**
 * The Documents tab: the LONG document catalogue and reader. Presentation of the store; it reads nothing itself.
 * Space V2 mock (#1946): one toolbar (search, filters, coverage, Upload/Reindex), then the full-bleed table.
 */
export function LongDocuments({ snapshot, store, lead }) {
  store.attach(snapshot);
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
  // A submission outcome belongs to the session and epoch that produced it.
  const scope = `${snapshot.identity.sessionGeneration}:${snapshot.identity.epoch}`;
  const [submitted, setSubmitted] = useState(null);
  const feedback = submitted?.scope === scope ? submitted.result : null;
  const onFeedback = result => setSubmitted({ scope, result });
  const section = snapshot.sections.longDocuments;
  const filterGroup = useRef(null);
  const root = useRef(null);
  const openKey = useRef(null);
  // A deep link ("Show documents") moves focus to the filters once it is applied.
  useEffect(() => {
    if (!state.focusPending || !filterGroup.current) return;
    filterGroup.current.focus();
    store.ackFocus();
  }, [state.focusPending, store]);

  // Focus returns to the row that opened the reader.
  const reader = state.reader;
  useEffect(() => {
    if (reader) { openKey.current = reader.key; return; }
    const key = openKey.current;
    openKey.current = null;
    if (!key) return;
    const row = [...(root.current?.querySelectorAll('[data-document-key]') || [])].find(node => node.dataset.documentKey === key);
    (row || filterGroup.current)?.focus({ preventScroll: true });
  }, [reader]);

  const denied = state.load === 'denied' || section.status === 'unauthorized';
  if (denied) {
    return <div className="hm-ldocs" data-ldocs-state="denied">
      {lead ? <div className="hm-space-toolbar">{lead}</div> : null}
      <EmptyState headingLevel={3} title="Documents unavailable"
        description="Your access does not include this space's LONG documents, or it was revoked. Nothing is shown from an earlier reading." />
    </div>;
  }

  if (state.load === 'waiting') {
    // #2915: the first document is what connects LONG, so the toolbar keeps Upload (and Reindex) when the caller holds them.
    const offered = ['long_ingest_async', 'long_reindex'].some(name => documentaryActions(snapshot)?.[name] === true);
    return <div className="hm-ldocs" data-ldocs-state="waiting">
      {lead || offered ? <div className="hm-space-toolbar">
        {lead ? <>{lead}{offered ? <span className="hm-space-toolbar-sep" aria-hidden="true" /> : null}</> : null}
        {offered ? <span className="hm-ldocs-tools"><LongActions key={scope} snapshot={snapshot} store={store} onFeedback={onFeedback} /></span> : null}
      </div> : null}
      <LongFeedback key={scope} snapshot={snapshot} store={store} feedback={feedback} onFeedback={onFeedback} />
      <EmptyState headingLevel={3} title="Waiting for LONG indexing"
        description="LONG connects automatically when you add a document. Its catalogue has not been inspected yet." />
    </div>;
  }

  const rows = state.rows;
  const filtered = hasCriteria(state.criteria);
  const localActive = state.local.some(c => c.operator === 'isEmpty' || c.operator === 'isNotEmpty' || c.values?.length) || !isDefaultSort(state.sort);
  const visible = visibleRows(rows, { local: state.local, sort: state.sort });
  const info = coverage({ loaded: rows.length, total: state.total, partial: state.partial, filtered, localActive });
  const loadingFirst = !state.hasLoaded && state.load !== 'error' && state.load !== 'denied';
  const failedFirst = !state.hasLoaded && (state.load === 'error' || section.status === 'error');

  const fields = [
    { id: 'status', label: 'Status', selection: 'multiple', options: STATUS_FILTERS.map(value => ({ value, label: STATUS_LABELS[value], color: STATUS_COLOR[value] })) },
    { id: 'type', label: 'File type', selection: 'multiple', options: typeOptions(rows).map(option => ({ ...option, label: option.value === 'other' ? 'Other' : option.value.toUpperCase() })) },
  ];
  const left = state.total === null ? null : Math.max(0, state.total - rows.length);

  return <div className="hm-ldocs" ref={root} data-ldocs-state={failedFirst ? 'error' : loadingFirst ? 'loading' : state.load} aria-busy={state.busy || undefined}>
    <div className="hm-space-toolbar">
      {lead ? <>{lead}<span className="hm-space-toolbar-sep" aria-hidden="true" /></> : null}
      <Search store={store} query={state.criteria.query} label="Search documents" />
      <div className="hm-ldocs-filters" ref={filterGroup} tabIndex={-1} role="group" aria-label="Document filters">
        <FilterBar aria-label="Filter documents" fields={fields} value={state.conditions} onValueChange={store.setConditions} />
      </div>
      <span className="hm-ldocs-tools">
        {state.hasLoaded ? <span className="hm-ldocs-muted hm-ldocs-count" role="status" data-ldocs-coverage={info.complete ? 'complete' : 'partial'}>
          {info.text}{info.note ? ` · ${info.note}` : ''}{state.busy ? <span className="hm-ldocs-updating"><Spinner label="Updating" /> Updating…</span> : null}
        </span> : null}
        <LongActions key={scope} snapshot={snapshot} store={store} onFeedback={onFeedback} />
      </span>
    </div>

    <LongFeedback key={scope} snapshot={snapshot} store={store} feedback={feedback} onFeedback={onFeedback} />

    {failedFirst ? <Banner status="danger" title="Could not load documents"
      actions={<Button variant="secondary" size="sm" onClick={() => { store.refresh().catch(() => {}); }}>Retry</Button>}>
      The document catalogue did not answer. LONG may be unreachable. Nothing is shown as empty.
    </Banner> : loadingFirst ? <div className="hm-ldocs-state" role="status"><Spinner label="Loading" /> Loading documents…</div> : <>
      {state.load === 'stale' ? <Banner status="warning" title="Showing the last loaded documents">The latest read failed, so these rows may be out of date.</Banner> : null}
      {state.partial || state.warnings.length ? <Banner status="warning" title="Partial document catalogue">
        {state.warnings.length ? state.warnings.map((message, index) => <span key={index} className="hm-ldocs-line">{message}</span>) : 'Some documents may be unavailable.'}
      </Banner> : null}
      {visible.length ? <Table aria-label="LONG documents" surface="raised" stickyHeader>
        <TableHeader><TableRow>{COLUMNS.map(column => <SortHead key={column.key} column={column} sort={state.sort} store={store} />)}</TableRow></TableHeader>
        <TableBody>
          {visible.map(row => <TableRow key={row.key} data-document-key={row.key} selected={state.reader?.key === row.key}
            onActivate={row.openable ? () => store.open(row) : undefined}>
            <TableCell><span className="hm-ldocs-doc"><span className="hm-ldocs-doc-name">{row.filename}</span>
              {row.source ? <span className="hm-ldocs-muted hm-ldocs-path" title={row.source}>{row.source}</span> : null}</span></TableCell>
            <TableCell><OriginBadge origin={row.origin} /></TableCell>
            <TableCell><StatusLozenge status={row.status} /></TableCell>
            <TableCell><Ago value={row.ingestedAt} /></TableCell>
            <TableCell align="end">{formatBytes(row.sizeBytes)}</TableCell>
          </TableRow>)}
          <TableRow data-ldocs-end=""><TableCell colSpan={COLUMNS.length}><span className="hm-ldocs-end">{state.more
            ? <Button variant="ghost" size="sm" disabled={state.busy} onClick={() => store.loadMore()}>
              {left === null ? 'Show more documents' : `Show ${Math.min(PAGE_LIMIT, left)} more documents`}</Button>
            : <span className="hm-ldocs-muted">{info.complete ? `All ${plural(rows.length, 'document')} shown` : `${plural(rows.length, 'document')} shown`}</span>}</span></TableCell></TableRow>
        </TableBody>
      </Table> : <Empty state={state} store={store} filtered={filtered} localEmpty={rows.length > 0} />}
    </>}
    <DocumentReader store={store} state={state} snapshot={snapshot} />
  </div>;
}
