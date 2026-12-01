import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
  ArrowDownIcon, ArrowUpIcon, Badge, Banner, BookmarkSimpleIcon, Button, Checkbox, CheckboxGroup, ClockIcon, Collapsible, ColumnsIcon,
  Dialog, DialogClose, Drawer, DrawerClose, EmptyState, FilterBar, Icon, Input, InputGroup, Kbd, MagnifyingGlassIcon, NotebookIcon, Popover, Radio, RadioGroup,
  Spinner, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, UserIcon, matchesFilters,
} from '@lesur-ai/hivemind-ui';
import {
  CATEGORY_COLOR, DATE_OPTIONS, NOTE_COLUMNS, SHORT_PAGE, consolidateControl, consolidationRights, coverage, filterFields, matchesQuery, nextLimit,
  notePreview, noteValues, sortNotes,
} from './short.js';

// Notes are literal text: every value below reaches the DOM as a React text
// node. Nothing from a note is ever parsed as markup, a URL or a style.
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

function ago(value, now) {
  const at = value ? Date.parse(value) : NaN;
  if (Number.isNaN(at)) return 'unknown';
  const minutes = Math.round((now - at) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

// The Portal's shared timestamp formatter when present: local text, exact title.
function stamp(value) {
  try {
    const result = typeof window.fmtTimestamp === 'function' && value ? window.fmtTimestamp(String(value)) : null;
    if (result?.text) return { text: [result.text, result.zone].filter(Boolean).join(' '), title: result.title || String(value) };
  } catch { /* fall through to the raw value */ }
  return value ? { text: String(value), title: String(value) } : null;
}

function SearchBox({ value, onChange }) {
  const input = useRef(null);
  useEffect(() => {
    function onKey(event) {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey || event.defaultPrevented) return;
      if (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [role="dialog"]')) return;
      event.preventDefault();
      input.current?.focus();
    }
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);
  return <div className="hm-space-short-search"><InputGroup start={<Icon icon={MagnifyingGlassIcon} />} end={<Kbd aria-label="Shortcut: slash">/</Kbd>}>
    <Input ref={input} size="sm" type="search" aria-label="Search loaded live notes" placeholder="Search loaded notes" autoComplete="off"
      value={value} onChange={event => onChange(event.target.value)} />
  </InputGroup></div>;
}

function NoteDrawer({ note, gone, spaceId, onClose }) {
  const received = stamp(note.timestamp);
  const facts = [['Agent', note.agent], ['Category', note.category ? <Badge color={CATEGORY_COLOR[note.category] || 'gray'}>{note.category}</Badge> : null],
    ['Tags', note.tags.length ? <span className="hm-space-short-tags">{note.tags.map(tag => <Badge key={tag} color="gray">{tag}</Badge>)}</span> : null]];
  const technical = [['File', note.filename], ['Note', note.noteId], ['Space', spaceId]];
  return <Drawer open side="right" closeLabel="Close note" onOpenChange={open => { if (!open) onClose(); }}
    footer={<span className="hm-space-base-hit"><DrawerClose>Close</DrawerClose></span>}
    title={`${note.agent || 'Unknown agent'} · ${note.category || 'uncategorised'}`}
    description={received ? <>Received <span title={received.title}>{received.text}</span></> : 'Reception time unavailable'}>
    <div className="hm-space-short-detail hm-space-short-drawer">
      {gone ? <Banner status="warning" title="No longer in the loaded notes">
        It may have been consolidated into MID. This is the copy you opened.</Banner> : null}
      <div className="hm-space-short-full" data-testid="short-note-content">{note.content}</div>
      <dl className="hm-space-short-facts">{facts.filter(([, value]) => value).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <Collapsible title="Technical details"><dl className="hm-space-short-facts hm-space-short-code">
        {technical.filter(([, value]) => value).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></Collapsible>
    </div>
  </Drawer>;
}

// The action is guarded by the server; this dialog only makes its scope explicit.
export function ConsolidateDialog({ snapshot, identity, waiting, onClose }) {
  const rights = consolidationRights(identity());
  // Agents default to their own notes; a person confirms the explicit all-agent scope.
  const [scope, setScope] = useState(rights.browser ? 'all' : 'mine');
  const [state, setState] = useState(null);
  const busy = state?.busy === true;
  const result = state?.result;
  const started = ['running', 'queued'].includes(result?.status);
  const mineBlocked = scope === 'mine' && !rights.agent;
  async function confirm() {
    setState({ busy: true });
    const outcome = await snapshot.act('consolidate', { scope });
    setState({ result: outcome });
    if (['running', 'queued'].includes(outcome?.status)) void snapshot.refresh().catch(() => {});
  }
  const total = Number.isSafeInteger(waiting) ? `${plural(waiting, 'note')} ${waiting === 1 ? 'is' : 'are'} waiting in this space` : '';
  const scopeText = scope === 'all' ? (total ? `${total}. ` : '')
    : total ? `${total} across all agents; only those written as ${rights.agent || 'your agent'} are consolidated. `
      : `Only notes written as ${rights.agent || 'your agent'} are consolidated. `;
  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }} size="md" title="Consolidate SHORT notes into MID"
    description={`The language model summarizes the waiting notes of ${snapshot.identity.spaceId} into the Memory Bank. Processed notes leave SHORT.`}
    footer={started || result ? <DialogClose>Close</DialogClose> : <>
      <DialogClose disabled={busy}>Cancel</DialogClose>
      <Button variant="primary" disabled={busy || mineBlocked} onClick={() => { void confirm(); }}>{busy ? 'Working…' : 'Consolidate'}</Button></>}>
    {result ? <Banner status={started ? 'success' : 'danger'} announce title={started ? (result.status === 'running' ? 'Consolidation running' : 'Consolidation queued') : 'Consolidation not confirmed'}>
      {started ? 'Follow it in the space’s consolidation jobs.' : result.status === 'stale' ? 'The space changed while this was running. Check the jobs before trying again.'
        : typeof result.message === 'string' && result.message ? result.message : 'The outcome is unknown; check the jobs before trying again.'}</Banner>
      : <div className="hm-space-short-detail">
        <RadioGroup label="Notes to consolidate" value={scope} disabled={busy} onValueChange={setScope}>
          {!rights.browser ? <Radio value="mine" label="My notes" description={rights.agent ? `Only notes written as ${rights.agent}.` : 'Needs your agent identity.'} /> : null}
          <Radio value="all" label="All agents" disabled={!rights.manage} description={rights.manage ? 'Every agent’s notes in this space.' : 'Needs manage or admin permission.'} />
        </RadioGroup>
        <p className="hm-space-short-scope" data-testid="consolidate-scope">
          {scopeText}Search and filters don’t apply: the server picks the notes, including ones not loaded here.</p>
      </div>}
  </Dialog>;
}

/**
 * The SHORT table and note reader. State that must survive a refresh (filters,
 * sort, columns, page size, the open note) lives in the per-mount store; the
 * notes themselves come from the frame's `short` section.
 */
export function ShortNotes({ snapshot, lead, store, identity }) {
  const state = useSyncExternalStore(store.subscribe, store.get);
  const [dialog, setDialog] = useState(null);
  const section = snapshot.sections.short;
  const data = section?.data;
  const notes = useMemo(() => data?.notes || [], [data]);
  const now = Date.now();
  const options = useMemo(() => filterFields(notes), [notes]);
  const fields = useMemo(() => [
    { id: 'agent', label: 'Agent', icon: UserIcon, selection: 'multiple', options: options.agent.map(value => ({ value, label: value })) },
    { id: 'category', label: 'Category', icon: BookmarkSimpleIcon, selection: 'multiple', options: options.category.map(value => ({ value, label: value, color: CATEGORY_COLOR[value] || 'gray' })) },
    { id: 'tag', label: 'Tag', icon: NotebookIcon, selection: 'multiple', options: options.tag.map(value => ({ value, label: value })) },
    { id: 'date', label: 'Received', icon: ClockIcon, selection: 'single', options: DATE_OPTIONS.map(option => ({ ...option })) },
  ], [options]);
  const rows = useMemo(() => sortNotes(notes.filter(note => matchesQuery(note, state.query)
    && matchesFilters(state.conditions, field => noteValues(note, field, now))), state.sort), [notes, state.query, state.conditions, state.sort, now]);
  const metadata = snapshot.sections.metadata.data;
  const waiting = Number.isSafeInteger(metadata?.live?.notes_count) ? metadata.live.notes_count : null;
  // The action names a count only from a current space read, never a stale one.
  const currentWaiting = ['ready', 'loading'].includes(snapshot.sections.metadata.status) ? waiting : null;
  const rights = consolidationRights(identity());
  const control = consolidateControl(rights, currentWaiting);
  const columns = NOTE_COLUMNS.filter(column => state.columns.includes(column.key));
  const filtered = state.query.trim() !== '' || state.conditions.length > 0;
  const hasData = !!data;
  const shortAgent = snapshot.route.shortAgent || null;
  const info = hasData && !shortAgent ? coverage({ loaded: notes.length, shown: rows.length, hasMore: data.hasMore === true,
    limit: data.limit, filtered, serverTotal: waiting }) : null;
  const knownEmpty = !!info?.complete && notes.length === 0;
  const noMatch = shortAgent ? filtered && notes.length > 0 : filtered && !knownEmpty;
  const paged = shortAgent && hasData && (state.offsets.length > 1 || data.nextOffset !== null);
  const pageCoverage = paged && notes.length ? `${data.offset + 1}–${data.offset + notes.length} of ${plural(data.matchingTotal, 'note')}` : '';
  const retained = state.openScope === shortAgent ? state.open : null;
  const live = retained ? notes.find(note => note.key === retained.key) : null;
  const busy = section?.status === 'loading' || snapshot.busy;

  // An explicit denial withdraws the opened note too: it is read data of this space.
  const denied = section?.status === 'unauthorized';
  useEffect(() => { if (denied && store.get().open) store.set({ open: null }); }, [denied, store]);
  // The frame unmounts every slot while the space itself is refused: nothing opened may outlive it.
  useEffect(() => () => { if (store.get().open) store.set({ open: null }); }, [store]);

  async function loadMore() {
    const wasBusy = snapshot.busy;
    store.set({ limit: nextLimit(state.limit), more: true });
    try {
      await snapshot.refresh();
      // A refresh already in flight was started with the previous limit.
      if (wasBusy) await snapshot.refresh();
    } catch { /* the section carries the stale/error state */ } finally { store.set({ more: false }); }
  }
  function movePage(offsets) {
    store.set({ offsets, open: null });
    void snapshot.refresh().catch(() => {});
  }
  const clear = () => store.set({ query: '', conditions: [] });
  const head = column => {
    if (!column.sort) return <TableHead key={column.key}>{column.label}</TableHead>;
    const active = state.sort.key === column.sort;
    return <TableHead key={column.key} aria-sort={active ? (state.sort.order === 'desc' ? 'descending' : 'ascending') : undefined}>
      <button type="button" className="hm-space-short-sort"
        onClick={() => store.set({ sort: { key: column.sort, order: active && state.sort.order === 'desc' ? 'asc' : 'desc' } })}>
        {column.label}<Icon icon={active && state.sort.order === 'asc' ? ArrowUpIcon : ArrowDownIcon} size="sm" data-sort-hint={active ? undefined : ''} />
      </button></TableHead>;
  };
  const cell = (column, note) => {
    switch (column.key) {
    case 'content': return <TableCell key="content"><span className="hm-space-short-cell">{notePreview(note.content)}</span></TableCell>;
    case 'category': return <TableCell key="category">{note.category ? <Badge color={CATEGORY_COLOR[note.category] || 'gray'}>{note.category}</Badge> : '—'}</TableCell>;
    case 'tags': return <TableCell key="tags"><span className="hm-space-short-tags">{note.tags.slice(0, 3).map(tag => <Badge key={tag} color="gray">{tag}</Badge>)}
      {note.tags.length > 3 ? <span className="hm-space-short-muted">{`+${note.tags.length - 3}`}</span> : null}</span></TableCell>;
    case 'agent': return <TableCell key="agent">{note.agent || '—'}</TableCell>;
    default: return <TableCell key="time"><span title={stamp(note.timestamp)?.title}>{ago(note.timestamp, now)}</span></TableCell>;
    }
  };

  const footer = paged ? <span className="hm-space-short-end">
    <Button size="sm" disabled={busy || state.offsets.length === 1} onClick={() => movePage(state.offsets.slice(0, -1))}>Previous notes</Button>
    <Button size="sm" disabled={busy || data.nextOffset === null} onClick={() => movePage([...state.offsets, data.nextOffset])}>Next notes</Button>
    <span className="hm-space-short-muted">Search and filters apply to this page.</span>
  </span> : info ? <span className="hm-space-short-end">
    {info.canLoadMore ? <Button variant="ghost" size="sm" disabled={state.more} onClick={() => { void loadMore(); }}>
      {state.more ? 'Loading…' : `Load ${SHORT_PAGE} more notes`}</Button> : null}
    {info.note ? <span className="hm-space-short-muted" data-testid="short-coverage-note">{info.note}</span> : null}
  </span> : null;

  let body;
  if (!hasData && ['idle', 'loading'].includes(section?.status)) {
    body = <div className="hm-space-short-state" role="status"><Spinner label="Loading" /> Loading live notes…</div>;
  } else if (section?.status === 'unauthorized') {
    body = <Banner status="warning" title="Live notes unavailable">{shortAgent
      ? 'This agent’s notes are unavailable with your current account or space access.'
      : 'Your access to this space does not include reading its live notes.'}</Banner>;
  } else if (!hasData) {
    body = <Banner status="danger" title="Couldn’t load live notes" actions={<Button variant="secondary" size="sm" onClick={() => { void snapshot.refresh().catch(() => {}); }}>Try again</Button>}>
      The server did not return the live notes. Nothing is shown until a read succeeds.</Banner>;
  } else {
    body = <>
      {section.status === 'stale' ? <Banner status="warning" className="hm-space-short-banner" title="Showing the last loaded notes"
        actions={<Button variant="secondary" size="sm" onClick={() => { void snapshot.refresh().catch(() => {}); }}>Try again</Button>}>
        The latest refresh failed, so these notes may be out of date.</Banner> : null}
      {!rows.length
        ? <><EmptyState headingLevel={3} title={noMatch ? (!shortAgent && info?.complete ? 'No notes match' : 'No loaded note matches')
          : shortAgent ? 'No live notes from this agent' : knownEmpty ? 'No live notes waiting' : 'No notes loaded'}
          description={noMatch ? `Try other words, or clear the search and filters.${!shortAgent && info?.complete ? '' : ' Notes that are not loaded are not searched.'}`
            : 'Agents write live notes here. They wait in SHORT until the next consolidation.'}
          actions={filtered ? <Button variant="secondary" size="sm" onClick={clear}>Clear search and filters</Button> : null} />
          {/* A page that holds the match can still be ahead: paging never depends on having rows. */}
          {paged || info?.canLoadMore || info?.note ? <div className="hm-space-short-footer">{footer}</div> : null}</>
        : <Table aria-label="Live notes" surface="raised" stickyHeader>
          <TableHeader><TableRow>{columns.map(head)}</TableRow></TableHeader>
          <TableBody>
            {rows.map(note => <TableRow key={note.key} aria-label={`Open note by ${note.agent || 'unknown agent'}`} onActivate={() => store.set({ open: note, openScope: shortAgent })}>
              {columns.map(column => cell(column, note))}</TableRow>)}
            {paged || info?.canLoadMore || info?.note ? <TableRow data-short-end=""><TableCell colSpan={columns.length}>{footer}</TableCell></TableRow> : null}
          </TableBody>
        </Table>}
    </>;
  }

  return <div className="hm-space-short" data-short-status={section?.status} data-short-complete={info ? String(info.complete) : undefined}>
    {shortAgent && <Banner status="information" title={data?.agentName ? `Notes by ${data.agentName}` : 'Filtered by agent'}
      actions={<Button size="sm" onClick={() => { void snapshot.select('memory', 'short').catch(() => {}); }}>Show all agents</Button>}>
      This view uses the agent’s recorded identity, including notes written under an earlier name.
    </Banner>}
    <div className="hm-space-toolbar">
      {lead ? <>{lead}<span className="hm-space-toolbar-sep" aria-hidden="true" /></> : null}
      <SearchBox value={state.query} onChange={query => store.set({ query })} />
      <div className="hm-space-short-filterbar"><FilterBar aria-label="Filter loaded live notes" fields={fields} value={state.conditions}
        onValueChange={conditions => store.set({ conditions })} /></div>
      {/* One trailing group: it stays at the end of its line when the toolbar wraps. */}
      <div className="hm-space-short-actions">
        <span className="hm-space-short-muted" role="status" data-testid="short-coverage">{info?.text || pageCoverage}</span>
        <Button variant="primary" size="sm" disabled={!snapshot.actions.consolidate?.enabled || !rights.write || control.nothing}
          title={rights.write ? undefined : 'Write permission is required'} onClick={() => setDialog('consolidate')}>{control.label}</Button>
        <Popover trigger={<Button variant="ghost" size="icon-sm" aria-label="Display options"><Icon icon={ColumnsIcon} /></Button>} title="Display" align="end" tooltip="Columns">
          <div className="hm-space-short-menu"><CheckboxGroup label="Columns" value={state.columns}
            onValueChange={values => store.set({ columns: ['content', ...values.filter(key => key !== 'content')] })}>
            {NOTE_COLUMNS.map(column => <Checkbox key={column.key} value={column.key} label={column.label} disabled={column.locked} />)}
          </CheckboxGroup></div>
        </Popover>
      </div>
    </div>
    {body}
    {retained && !denied ? <NoteDrawer note={live || retained} gone={!live && hasData && !busy} spaceId={snapshot.identity.spaceId} onClose={() => store.set({ open: null })} /> : null}
    {dialog === 'consolidate' ? <ConsolidateDialog snapshot={snapshot} identity={identity} waiting={waiting} onClose={() => setDialog(null)} /> : null}
  </div>;
}
