import {
  DEFAULT_SORT, MAX_AUTO_REFRESH_PAGES, PAGE_LIMIT, hasCriteria, learnedEntities, mergePage, normalizeCriteria, normalizePage,
  pageRequest, readerResult, sameCriteria, splitConditions, conditionsFor,
} from './documents-model.js';
import { createLongJobActions } from './job-actions.js';

// An archive read goes on through the oldest archive loaded within this many pages beyond those loaded (#2769).
const READ_THROUGH_PAGES = 5;

const idKey = identity => `${identity.view}\u0000${identity.spaceId}\u0000${identity.sessionGeneration}\u0000${identity.epoch}`;

function initialState() {
  return {
    criteria: normalizeCriteria(), conditions: [], local: [], sort: DEFAULT_SORT,
    rows: [], total: null, partial: false, warnings: [], more: false, next: 0, pages: 0, loadedCriteria: normalizeCriteria(),
    load: 'idle', busy: false, hasLoaded: false, updatedAt: null, catalogTotal: null,
    reader: null, evidence: null, focusPending: false,
  };
}

/**
 * Session-bound store of the LONG documents module. One instance serves one
 * Space composition. All reads go through the frame's scoped context (reader
 * context or explicit actions), so they inherit the space, the abort signal and
 * the identity guard. The store adds the module's own ordering guards:
 *  - `epoch` changes with the server criteria; results of an older epoch are dropped;
 *  - `ticket` orders replacing loads; an append is dropped if a replacement ran meanwhile;
 *  - the reader and evidence tickets drop answers for a document that is no longer open.
 * A single flight per kind keeps the latest wish: typing never stacks requests.
 */
export function createLongDocuments({ pageLimit = PAGE_LIMIT, origin = 'document' } = {}) {
  const archive = origin === 'mid_archive';
  const firstAction = archive ? 'longArchivesFirst' : 'longDocumentsFirst';
  const moreAction = archive ? 'longArchivesMore' : 'longDocumentsMore';
  const readAction = archive ? 'longArchiveGet' : 'longDocumentGet';
  const evidenceAction = archive ? 'longArchiveEvidence' : 'longGraphEvidence';
  let state = initialState();
  let bound = null;      // identity key the state belongs to
  let latest = null;     // latest published snapshot: owner of act()
  let epoch = 0;
  let ticket = 0;
  let readerTicket = 0;
  let evidenceTicket = 0;
  // Archive reads pending, by origin (#2769): `load` the first read, Retry or "Refresh the catalogue"; `more` "Load more";
  // `refresh` the Space refresh, explicit or automatic (`refresh.automatic`). Each carries the epoch it reads for.
  const flights = { load: null, more: null, refresh: null, reader: null, evidence: null };
  // One archive read at a time, and one the person started is never superseded (contract points 7 and 9 on #2769). Only a
  // read of the current epoch counts: one left behind when Long was left must not hold back the list shown again.
  const ofThisEpoch = flight => !!flight && flight.epoch === epoch;
  const deliberatePending = () => ofThisEpoch(flights.load) || ofThisEpoch(flights.more) || (ofThisEpoch(flights.refresh) && !flights.refresh.automatic);
  const listeners = new Set();

  const emit = patch => {
    state = { ...state, ...patch };
    for (const listener of [...listeners]) listener();
  };
  // `notify` is false during a React render, which must not update subscribers.
  function bind(identity, notify = true) {
    const key = idKey(identity);
    if (bound === key) return;
    bound = key;
    epoch += 1; ticket += 1; readerTicket += 1; evidenceTicket += 1;
    // A first read asked for by the list shown before is not read again for a list that is no longer shown (#2769).
    if (archive && flights.load) flights.load.again = false;
    state = initialState();
    if (notify) for (const listener of [...listeners]) listener();
  }
  const live = () => bound !== null && latest !== null && idKey(latest.identity) === bound;
  const onDocumentsTab = () => latest?.route.tab === 'documents';

  /** Pages of one load, through a scoped call. Pure with respect to the store. */
  async function fetchPages({ call, isCurrent, identity }, { criteria, offset, pages }) {
    let rows = [];
    let at = offset;
    let last = null;
    let consumed = 0;
    const warnings = new Set();
    for (let index = 0; index < pages; index += 1) {
      if (!isCurrent()) return { kind: 'superseded' };
      let result;
      try { result = await call('long_document_list', pageRequest(criteria, at, pageLimit, origin)); }
      catch { return isCurrent() ? { kind: 'error' } : { kind: 'superseded' }; }
      if (!isCurrent()) return { kind: 'superseded' };
      last = normalizePage(result, { offset: at, limit: pageLimit });
      if (last.kind !== 'ok') return { kind: last.kind };
      if (archive && (result.space_id !== identity.spaceId || last.rows.some(row => row.origin.value !== origin))) return { kind: 'error' };
      consumed += 1;
      rows = mergePage(rows, last);
      last.warnings.forEach(item => warnings.add(item));
      at = last.next;
      if (!last.more) break;
    }
    return { kind: 'ok', rows, total: last.total, partial: last.partial, warnings: [...warnings], more: last.more, next: at, pages: consumed };
  }

  /**
   * The archive list on screen is always the server's own list, in its order, read from the first page through a boundary,
   * or that list frozen (#2769, arbitration on the ticket). New compactions arrive at the top and push what was loaded to
   * later pages, so a remembered offset means nothing: every read, refresh or "Load more", starts at the first page and
   * goes on until it has read the boundary again: the key of the oldest archive loaded, nothing derived from it. "Load
   * more" is the same read with `extra` set to one page beyond it. The catalogue tool has no cursor, so this bounded page
   * read is the contract: a read that reaches the confirmed end of the list is complete (a removed boundary then simply
   * leaves it); one that cannot read the boundary within READ_THROUGH_PAGES extra pages, that meets a partial page, or
   * whose last page only seems to end the list (empty short of the total), answers `incomplete`; the caller then keeps the
   * list frozen, as for a failed or refused page. Pure with respect to the store.
   */
  async function readArchives({ call, isCurrent: frameCurrent, identity }, { criteria, boundary = null, pages = 1, extra = 0, mine = () => true }) {
    // A read stops at once when it no longer serves the list shown: Long was left, or a read the person started took over.
    const isCurrent = () => frameCurrent() && mine();
    const passed = rows => boundary === null || rows.some(row => row.key === boundary);
    let rows = [];
    let offset = 0;
    let last = null;
    let consumed = 0;
    let passedAt = null;
    const warnings = new Set();
    while (consumed < pages + READ_THROUGH_PAGES + extra) {
      if (!isCurrent()) return { kind: 'superseded' };
      let result;
      try { result = await call('long_document_list', pageRequest(criteria, offset, pageLimit, origin)); }
      catch { return isCurrent() ? { kind: 'error' } : { kind: 'superseded' }; }
      if (!isCurrent()) return { kind: 'superseded' };
      last = normalizePage(result, { offset, limit: pageLimit });
      if (last.kind !== 'ok') return { kind: last.kind };
      if (result.space_id !== identity.spaceId || last.rows.some(row => row.origin.value !== origin)) return { kind: 'error' };
      // A partial page, even a non-empty one, leaves the read incomplete: nothing of it is merged (contract points 6, 10).
      if (last.partial) return { kind: 'incomplete' };
      consumed += 1;
      rows = mergePage(rows, last);
      last.warnings.forEach(item => warnings.add(item));
      offset = last.next;
      if (passedAt === null && passed(rows)) passedAt = consumed;
      if (!last.more || (passedAt !== null && consumed - passedAt >= extra)) break;
    }
    const ended = !last.more && !last.partial && (last.total === null ? last.returned < pageLimit : last.next >= last.total);
    // Complete through the boundary, and for "Load more" one page past it, or on a confirmed end (contract points 2 to 4).
    // A read that stopped on a page whose end is not confirmed (empty short of the total) is incomplete, even past its
    // boundary: that page is not the page past it (point 6, review round 7).
    if (!ended && (!last.more || passedAt === null || consumed - passedAt < extra)) return { kind: 'incomplete' };
    return { kind: 'ok', rows, total: last.total, partial: last.partial, warnings: [...warnings], more: last.more, next: offset, pages: consumed };
  }

  // `act` answers {status:'unavailable'|'stale'} when the frame withdrew the work.
  const outcomeOf = result => (result?.kind ? result : { kind: result?.status === 'error' ? 'error' : 'superseded' });

  function commitReplace(outcome, criteria) {
    if (outcome.kind === 'superseded') { emit({ busy: false }); return; }
    // The archive list stays on screen beside the open archive: a later read that fails, is refused, finds LONG not ready
    // or cannot pass its boundary never empties nor merges into a list that was readable. It is frozen as shown, said to be
    // possibly out of date, and "Load more" is not offered until a read succeeds (its Retry reads the first page, #2769).
    if (archive && state.hasLoaded && ['denied', 'waiting', 'error', 'incomplete'].includes(outcome.kind)) { emit({ load: 'stale', busy: false, more: false }); return; }
    // With nothing loaded (the first read failed), an incomplete read merges nothing either: its banner stays.
    if (archive && outcome.kind === 'incomplete') { emit({ busy: false }); return; }
    if (outcome.kind === 'waiting') {
      emit({ ...initialState(), criteria, loadedCriteria: criteria, conditions: state.conditions, local: state.local, sort: state.sort, load: 'waiting' });
      return;
    }
    if (outcome.kind === 'denied') { emit({ load: 'denied', busy: false, rows: [], total: null, more: false, pages: 0, hasLoaded: false, catalogTotal: null }); return; }
    if (outcome.kind === 'error') { emit({ load: state.hasLoaded ? 'stale' : 'error', busy: false }); return; }
    // A partial answer that returned nothing is not an empty catalogue: keep the last complete reading.
    if (outcome.partial && !outcome.rows.length && state.hasLoaded) {
      emit({ load: 'stale', busy: false, warnings: outcome.warnings, ...(archive && { more: false }) }); return;
    }
    emit({
      rows: outcome.rows, total: outcome.total, partial: outcome.partial, warnings: outcome.warnings,
      more: outcome.more, next: outcome.next, pages: outcome.pages, loadedCriteria: criteria, load: 'ready', busy: false, hasLoaded: true, updatedAt: Date.now(),
      catalogTotal: !hasCriteria(criteria) && !outcome.partial && outcome.total !== null ? outcome.total : state.catalogTotal,
    });
  }

  /** Replace the loaded rows with a fresh read of the first page(s) for the current criteria. */
  function loadFirst() {
    if (!live()) return Promise.resolve();
    // An archive Retry or "Refresh the catalogue" is not run while another read the person started is pending (point 9);
    // it supersedes an automatic read, whose answer is then dropped by its ticket (point 7).
    if (archive && deliberatePending()) return flights.load?.promise ?? Promise.resolve();
    if (flights.load) { flights.load.again = true; return flights.load.promise; }
    const flight = { again: false, promise: null, epoch };
    flights.load = flight;
    flight.promise = (async () => {
      do {
        flight.again = false;
        if (!live()) break;
        const myEpoch = epoch;
        const myTicket = (ticket += 1);
        const criteria = state.criteria;
        emit({ busy: true });
        const outcome = outcomeOf(await latest.act(firstAction, { criteria, offset: 0, pages: 1 }));
        if (myEpoch !== epoch || myTicket !== ticket) { if (!flight.again) emit({ busy: false }); continue; }
        commitReplace(outcome, criteria);
      } while (flight.again && live());
    })().finally(() => { if (flights.load === flight) flights.load = null; });
    return flight.promise;
  }

  async function loadMore() {
    if (!live() || !state.more || state.busy || flights.load) return;
    // The next offset belongs to the criteria the rows were read with. After a failed criteria
    // change the rows are of the old criteria: restart from the first page (the stale warning
    // stays until that succeeds) instead of paging them under the new ones.
    if (!sameCriteria(state.loadedCriteria, state.criteria)) { await loadFirst(); return; }
    // An archive "Load more" never appends at a remembered offset: it reads the list again through one page past its
    // boundary and replaces it whole, like a refresh (one path mutates the archive list, #2769).
    // For the archive list `busy` marks only reads the person started, so the guard above keeps "Load more" from running
    // beside one (point 9) and lets it supersede an automatic read (points 7, 11).
    if (archive) {
      const flight = { epoch };
      flights.more = flight;
      try {
        const myEpoch = epoch;
        const myTicket = (ticket += 1);
        const criteria = state.criteria;
        emit({ busy: true });
        const outcome = outcomeOf(await latest.act(moreAction, { criteria, boundary: state.rows.at(-1)?.key ?? null, pages: Math.max(1, state.pages), extra: 1,
          mine: () => myEpoch === epoch && myTicket === ticket }));
        // An answer of an earlier epoch leaves `busy` to the reads of the list shown now.
        if (myEpoch !== epoch || myTicket !== ticket) { if (myEpoch === epoch) emit({ busy: false }); return; }
        commitReplace(outcome, criteria);
      } finally { if (flights.more === flight) flights.more = null; }
      return;
    }
    const myEpoch = epoch;
    const myTicket = ticket;
    const criteria = state.criteria;
    const offset = state.next;
    emit({ busy: true });
    const outcome = outcomeOf(await latest.act(moreAction, { criteria, offset, pages: 1 }));
    if (myEpoch !== epoch || myTicket !== ticket || state.next !== offset) { emit({ busy: false }); return; }
    if (outcome.kind === 'superseded') { emit({ busy: false }); return; }
    if (outcome.kind === 'denied' || outcome.kind === 'waiting') { commitReplace(outcome, criteria); return; }
    if (outcome.kind === 'error') { emit({ busy: false, load: 'stale' }); return; }
    emit({
      rows: mergePage(state.rows, { rows: outcome.rows }), total: outcome.total, partial: state.partial || outcome.partial,
      warnings: [...new Set([...state.warnings, ...outcome.warnings])], more: outcome.more, next: outcome.next, pages: state.pages + outcome.pages,
      load: 'ready', busy: false, updatedAt: Date.now(),
      catalogTotal: !hasCriteria(criteria) && !state.partial && !outcome.partial && outcome.total !== null ? outcome.total : state.catalogTotal,
    });
  }

  /** A change of server criteria starts a new epoch: older answers can no longer apply. */
  function setCriteria(next) {
    const criteria = normalizeCriteria({ ...state.criteria, ...next });
    if (sameCriteria(criteria, state.criteria)) return;
    epoch += 1;
    // The FilterBar owns its chips (ids, incomplete conditions): a new query leaves them alone.
    emit({ criteria, busy: true });
    void loadFirst();
  }

  function setConditions(conditions) {
    conditions = conditions.filter(condition => condition.field !== 'origin');
    const { server, local } = splitConditions(conditions);
    const criteria = normalizeCriteria({ ...state.criteria, ...server });
    const changed = !sameCriteria(criteria, state.criteria);
    if (changed) epoch += 1;
    emit({ conditions, local, criteria, ...(changed ? { busy: true } : {}) });
    if (changed) void loadFirst();
  }

  function setQuery(query) { setCriteria({ query }); }
  function setSort(sort) { emit({ sort }); }
  function clearFilters() {
    const criteria = normalizeCriteria();
    const changed = !sameCriteria(criteria, state.criteria);
    if (changed) epoch += 1;
    emit({ criteria, conditions: [], local: [], sort: DEFAULT_SORT, ...(changed ? { busy: true } : {}) });
    if (changed) void loadFirst();
  }

  /**
   * Entry point for alerts ("Show documents"): sets server criteria without touching
   * the route. The caller selects the Documents tab separately; whichever happens first,
   * the next read of this module uses these criteria.
   */
  function showDocuments(next = {}, identity) {
    // Alerts act before the module was ever rendered: bind the session first, or the first
    // attach would reset the criteria that were just set.
    if (identity) bind(identity);
    const criteria = normalizeCriteria(next);
    const changed = !sameCriteria(criteria, state.criteria);
    if (changed) epoch += 1;
    emit({ criteria, conditions: conditionsFor(criteria), local: [], focusPending: true, ...(changed ? { busy: true } : {}) });
    if (changed && live() && onDocumentsTab()) void loadFirst();
  }

  /* ───── reader ───── */
  function open(row) {
    if (!row?.openable) return;
    readerTicket += 1; evidenceTicket += 1;
    emit({ reader: { id: row.id, key: row.key, row, status: 'loading', result: null }, evidence: null });
    void runReader();
  }
  function close() {
    readerTicket += 1; evidenceTicket += 1;
    emit({ reader: null, evidence: null });
  }
  function runReader() {
    if (flights.reader) { flights.reader.again = true; return flights.reader.promise; }
    const flight = { again: false, promise: null };
    flights.reader = flight;
    flight.promise = (async () => {
      do {
        flight.again = false;
        const wanted = state.reader;
        if (!wanted || !live()) break;
        const mine = readerTicket;
        const scope = { origin, spaceId: latest.identity.spaceId };
        const raw = await latest.act(readAction, { id: wanted.id });
        if (mine !== readerTicket || state.reader?.id !== wanted.id) continue;
        const result = raw && raw.status === 'stale' ? { kind: 'error' }
          : raw && 'raw' in raw ? readerResult(raw.raw, wanted.id, scope) : { kind: 'error' };
        emit({ reader: { ...state.reader, status: result.kind, result } });
      } while (flight.again && live());
    })().finally(() => { if (flights.reader === flight) flights.reader = null; });
    return flight.promise;
  }
  function retryReader() {
    if (!state.reader) return;
    readerTicket += 1;
    emit({ reader: { ...state.reader, status: 'loading', result: null } });
    void runReader();
  }

  // A single flight that keeps the latest wish, as the reader does: a document opened while the previous one's graph view
  // is still being read waits for that read, then asks again for itself. An overlapping request would be refused by the
  // frame and left as a terminal "unavailable" without a retry (#2699 review round 1).
  function loadEvidence() {
    if (!state.reader || !live()) return Promise.resolve();
    evidenceTicket += 1;
    emit({ evidence: { status: 'loading', result: null } });
    if (flights.evidence) { flights.evidence.again = true; return flights.evidence.promise; }
    const flight = { again: false, promise: null };
    flights.evidence = flight;
    flight.promise = (async () => {
      do {
        flight.again = false;
        const reader = state.reader;
        // Only a document that asked for its entities is read: opening another one clears the wish (on-demand Documents).
        if (!reader || !live() || state.evidence?.status !== 'loading') break;
        const mine = evidenceTicket;
        const spaceId = latest.identity.spaceId;
        const raw = await latest.act(evidenceAction, {});
        if (mine !== evidenceTicket || state.reader?.id !== reader.id) continue;
        const answer = raw?.raw;
        const wrongScope = archive && answer?.status === 'ok' && (answer.archive !== true || answer.space_id !== spaceId);
        const result = wrongScope ? { kind: 'unavailable' } : learnedEntities(answer, reader.id);
        emit({ evidence: { status: result.kind, result } });
      } while (flight.again && live());
    })().finally(() => { if (flights.evidence === flight) flights.evidence = null; });
    return flight.promise;
  }

  /* ───── frame contract ───── */
  /**
   * The Space refresh of the archive list, explicit (the Refresh button) or automatic (Auto-refresh), through readArchives.
   * It reads nothing while the list is not shown (never read, or reset when Long was left) or while a read the person
   * started is pending: that read is the fresh one, and the Refresh button then refreshes the other sections only (point 9).
   * An automatic read never marks the shelf busy, so "Load more" stays available and supersedes it (points 7, 11). Two
   * Space refreshes never overlap: the frame runs one at a time and a later one, automatic or explicit, joins it (point 8).
   */
  async function refreshArchives(context) {
    bind(context.identity);
    const automatic = context.automatic === true;
    if (state.load === 'idle' || deliberatePending()) return { status: 'ok', skipped: true };
    const flight = { automatic, epoch };
    flights.refresh = flight;
    try {
      const myEpoch = epoch;
      const myTicket = (ticket += 1);
      const criteria = state.criteria;
      const stable = state.hasLoaded && sameCriteria(state.loadedCriteria, state.criteria);
      if (!automatic) emit({ busy: true });
      const outcome = await readArchives(context, {
        criteria, boundary: stable ? state.rows.at(-1)?.key ?? null : null, pages: stable ? Math.max(1, state.pages) : 1,
        mine: () => myEpoch === epoch && myTicket === ticket,
      });
      // Superseded by a read the person started (automatic only), or Long left or rebound: the read of the list shown now
      // owns the list and `busy`.
      if (myEpoch !== epoch || myTicket !== ticket) return { status: 'ok', superseded: true };
      if (outcome.kind === 'superseded') { if (!automatic) emit({ busy: false }); throw new Error('Stale Space request'); }
      commitReplace(outcome, criteria);
      if (outcome.kind === 'denied') return { status: 'access_denied' };
      if (outcome.kind === 'error') return { status: 'error', message: 'Document catalogue unavailable' };
      if (outcome.kind === 'waiting') return { status: 'ok', waiting: true };
      if (outcome.kind === 'incomplete') return { status: 'partial', total: state.total, loaded: state.rows.length };
      return { status: !outcome.rows.length ? 'empty' : 'ok', total: outcome.total, loaded: outcome.rows.length };
    } finally { if (flights.refresh === flight) flights.refresh = null; }
  }

  // The Documents catalogue is read by the frame on entry and on every Space refresh. The archive list reads itself when the
  // Long tab shows it and is reset when it leaves, so the frame only refreshes a list already shown: the Space's Refresh
  // and Auto-refresh then show a compaction that ended while Long stayed open, in its place (#2769).
  const readers = archive ? {
    longArchives: { tab: 'memory', when: route => route.tier === 'long', read: refreshArchives },
  } : {
    longDocuments: {
      tab: 'documents',
      async read(context) {
        bind(context.identity);
        // The loaded rows belong to the criteria they were read with. An automatic (timer) refresh
        // of a deeply paged catalogue keeps them instead of re-reading dozens of pages on every
        // tick, but it decides this BEFORE taking a ticket: a skipped refresh must never
        // supersede a filter change or a "load more" that is still in flight.
        const stable = state.hasLoaded && sameCriteria(state.loadedCriteria, state.criteria);
        if (context.automatic && state.pages > MAX_AUTO_REFRESH_PAGES && (stable || flights.load || state.busy)) return { status: 'ok', skipped: true };
        const myEpoch = epoch;
        const myTicket = (ticket += 1);
        const criteria = state.criteria;
        // A refresh re-reads every server page consumed, so nothing loaded is dropped; rows that do
        // not belong to the current criteria are not worth re-reading page by page.
        const pages = stable ? Math.max(1, state.pages) : 1;
        emit({ busy: true });
        const outcome = await fetchPages(context, { criteria, offset: 0, pages });
        if (outcome.kind === 'superseded') { emit({ busy: false }); throw new Error('Stale Space request'); }
        if (myEpoch !== epoch || myTicket !== ticket) { emit({ busy: false }); return { status: 'ok', superseded: true }; }
        commitReplace(outcome, criteria);
        if (outcome.kind === 'denied') return { status: 'access_denied' };
        if (outcome.kind === 'error') return { status: 'error', message: 'Document catalogue unavailable' };
        if (outcome.kind === 'waiting') return { status: 'ok', waiting: true };
        const partial = outcome.partial;
        return { status: !outcome.rows.length && !partial ? 'empty' : partial ? 'partial' : 'ok', total: outcome.total, loaded: outcome.rows.length };
      },
    },
  };

  const actions = {
    ...(!archive && createLongJobActions({ snapshot: () => latest })),
    // First page(s) and further pages are separate names: a pending "load more"
    // can never make the frame refuse a new first read after the criteria changed.
    [firstAction]: { run: fetchPages },
    [moreAction]: { run: archive ? readArchives : fetchPages },
    // Entry point of alerts ("Show documents"): criteria only; the caller selects the Documents tab.
    ...(!archive && { longShowDocuments: { run: (context, input) => {
      if (!context.isCurrent()) return { status: 'stale' };
      showDocuments(input, context.identity);
      return { status: 'ok' };
    } } }),
    [readAction]: {
      async run(context, input) {
        try {
          return { raw: await context.call('long_document_get', { document_id: input.id, include_content: true, origin }) };
        } catch { return context.isCurrent() ? { raw: { status: 'error' } } : { status: 'stale' }; }
      },
    },
    [evidenceAction]: {
      async run(context) {
        try { return { raw: await context.call('graph_status', { include_graph: true, ...(archive && { archive: true }) }) }; }
        catch { return context.isCurrent() ? { raw: { status: 'error' } } : { status: 'stale' }; }
      },
    },
  };

  return Object.freeze({
    readers, actions,
    /** Spread into the composition's `readers` and `actions`; `slot()` renders the memory body. */
    attach(snapshot) { bind(snapshot.identity, false); latest = snapshot; },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    getState: () => state,
    snapshot: () => latest,
    /** Pure header adapter: the unfiltered, complete catalogue count, else unknown. */
    headerCounts: snapshot => ({ documents: snapshot.identity && bound === idKey(snapshot.identity) ? state.catalogTotal : null, vault: null }),
    ackFocus() { if (state.focusPending) emit({ focusPending: false }); },
    showDocuments, setQuery, setConditions, setSort, clearFilters, loadMore, open, close, retryReader, loadEvidence,
    reset(notify = true) { bound = null; bind(latest.identity, notify); },
    loadFirst,
    refresh: () => (archive ? loadFirst() : latest?.refresh() ?? Promise.resolve()),
  });
}
