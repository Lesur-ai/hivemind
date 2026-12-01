// #1517 LONG documents module: lifecycle witness of the pure model and the session store
// over the real SV-BASE controller. Browser journeys own rendering; this controls hostile
// async ordering, paging arithmetic and the fail-closed classification of server answers.
import assert from 'node:assert/strict';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';
import vm from 'node:vm';

// An optional argument points at a (mutated) copy of frontend/portal/src/shell/space-base.
const base = process.argv[2] && process.argv[1] === fileURLToPath(import.meta.url)
  ? pathToFileURL(path.resolve(process.argv[2]) + path.sep) : new URL('../../frontend/portal/src/shell/space-base/', import.meta.url);
const load = file => import(new URL(file, base));
const { createSpaceController } = await load('controller.js');
const { FRAME_SCOPE } = await load('contracts.js');
const { createLongDocuments } = await load('long/documents-store.js');
const { captureStatus, countText, documentaryRead, documentsStatus, indexingIssue, redactEndpoint } = await load('long/status-model.js');
const { byCompaction, coverage, learnedEntities, mergePage, normalizePage, originOf, readerResult, splitConditions, statusOf, visibleRows } = await load('long/documents-model.js');

const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

function catalogue(count) {
  return Array.from({ length: count }, (_, index) => ({
    document_id: `d${index}`, filename: `f${index}.${index % 2 ? 'md' : 'pdf'}`, source_path: index === 1 ? 'mid-archive/x/f1.md' : `docs/f${index}`,
    sha256: `h${index}`, ingestion_status: index % 7 === 0 ? 'failed' : 'succeeded', origin: 'document',
    size_bytes: 100 + index, chunk_count: 1, ingested_at: '2026-10-01T00:00:00Z',
  }));
}

function harness({ documents = [...catalogue(250), ...catalogue(4).map((d, i) => ({ ...d, document_id: `archive${i}`, origin: 'mid_archive' }))], spaceId = 'billing-api', gate, capabilities, route = { tab: 'documents' }, origin, pageLimit } = {}) {
  const store = createLongDocuments({ ...(origin && { origin }), ...(pageLimit && { pageLimit }) });
  // The archive shelf lives on the Long tier of Memory; the Documents panel on the Documents tab.
  const home = origin === 'mid_archive' ? 'memory' : 'documents';
  const abort = new AbortController();
  const log = [];
  const state = { documents, answer: null, valid: true };
  let frame;
  const mount = { container: { isConnected: true }, spaceId, view: 'space-detail', sessionGeneration: 1, epoch: 1, signal: abort.signal, isCurrent: () => state.valid };
  const server = async (tool, args) => {
    log.push([tool, { ...args }]);
    if (gate) { const held = await gate(tool, args); if (held !== undefined) return held; }
    if (state.answer) { const out = await state.answer(tool, args); if (out !== undefined) return out; }
    if (tool === 'space_info') return { status: 'ok', space_id: spaceId, description: '', live: {}, bank: {} };
    if (tool === 'long_document_list') {
      const rows = documents.filter(d => (!args.status || d.ingestion_status === args.status) && (!args.origin || d.origin === args.origin)
        && (!args.query || d.filename.includes(args.query)));
      const page = rows.slice(args.offset, args.offset + args.limit);
      return { status: 'ok', space_id: spaceId, count: page.length, total_count: rows.length, limit: args.limit, offset: args.offset, documents: page };
    }
    if (tool === 'long_document_get') {
      const doc = documents.find(d => d.document_id === args.document_id && (!args.origin || d.origin === args.origin));
      return doc ? { status: 'ok', space_id: spaceId, document: { ...doc, content: `body ${doc.document_id}` }, content: `body ${doc.document_id}` }
        : { status: 'error', message: `Document '${args.document_id}' not found` };
    }
    if (tool === 'graph_status') return { status: 'ok', portal_actions: capabilities,
      graph_view: { status: 'ok', nodes: [], edges: [], total_node_count: 0, total_edge_count: 0 } };
    return { status: 'ok' };
  };
  const controller = createSpaceController({
    mount, spaceId, route, identity: () => ({ permissions: ['read'] }),
    callTool: (tool, args) => server(tool, args),
    // As in production, the panel (and so `attach`) only exists on the Documents tab (#1693).
    publish: next => { frame = next; if (next.route.tab === home) store.attach(next); }, breadcrumb: () => {},
    readers: { ...store.readers, ...(capabilities ? { graph: { tab: FRAME_SCOPE, read: context => context.call('graph_status') } } : {}) }, actions: store.actions,
  });
  return { store, controller, log, state, get frame() { return frame; }, end() { state.valid = false; abort.abort(); },
    lists: () => log.filter(([tool]) => tool === 'long_document_list').map(([, args]) => args) };
}

export async function verifySpaceLong() {
  const { jobResult } = await import('../../frontend/portal/src/shell/space-base/long/job-actions.js');
  assert.equal(jobResult({ status: 'error', code: 'auth17_remote_unqualified' }).status, 'unavailable');
  assert.match(jobResult({ status: 'changed_skipped', job_id: 'changed' }).message, /Replace/);
  assert.doesNotMatch(jobResult({ status: 'held', error: 'auth17_ticket_unavailable' }).message, /auth17_/);

  // #1676 R1-F2: current public composition already has a documentary
  // observation. A selected/loading/failed archive cannot replace its rights.
  {
    const { createLongJobActions } = await load('long/job-actions.js');
    const primary = { status: 'partial', data: { graph: { status: 'ok', embedded: true, bound: false,
      portal_actions: { long_ingest_async: true, long_reindex: true } } } };
    let snapshot = { graphArchive: true, sections: { overviewAlerts: primary, graph: { status: 'idle', data: null } } };
    const actions = createLongJobActions({ snapshot: () => snapshot });
    for (const graph of [{ status: 'idle', data: null }, { status: 'ready', data: { archive: true, connected: false } },
      { status: 'error', data: null }, { status: 'unauthorized', data: null }]) {
      snapshot = { ...snapshot, sections: { overviewAlerts: primary, graph } };
      assert.equal(actions.longUpload.allowed(), true);
      assert.equal(actions.longReindex.allowed(), true);
    }
    primary.status = 'loading';
    assert.equal(actions.longUpload.allowed(), true, 'retained documentary rights remain available during refresh');
    assert.equal(actions.longReindex.allowed(), true);
    for (const status of ['stale', 'unauthorized']) {
      primary.status = status;
      assert.equal(actions.longUpload.allowed(), false);
    }
    primary.status = 'loading';
    const retained = primary.data; primary.data = null;
    assert.equal(actions.longUpload.allowed(), false, 'a first load has no documentary receipt');
    primary.data = retained; primary.status = 'partial';
    primary.data.graph.portal_actions = { long_ingest_async: false, long_reindex: false };
    snapshot.sections.graph = { status: 'ready', data: { archive: true, portal_actions: { long_ingest_async: true, long_reindex: true } } };
    assert.equal(actions.longUpload.allowed(), false, 'archive flags cannot grant documentary rights');
    assert.equal(actions.longReindex.allowed(), false);
  }

  // #1613: the real frame supplies scope and capability receipts; one explicit
  // upload reaches the existing async job API with the exact byte checksum.
  {
    const capabilities = { long_ingest_async: true, long_reindex: true };
    const h = harness({ capabilities });
    h.state.answer = async tool => tool === 'long_ingest_async' ? { status: 'ok', items: [{ status: 'queued', job_id: 'ing_native' }] }
      : tool === 'long_ingest_status' ? { status: 'succeeded', job_id: 'ing_native' }
        : tool === 'long_reindex' ? { status: 'ok', phase: 'verified', activated: true } : undefined;
    await h.controller.refresh();
    const file = new File(['Canonical LONG bytes — UTF-8'], 'facts.md');
    const upload = { file, sourcePath: 'manual/facts.md', replace: false };
    assert.deepEqual(await h.controller.act('longUpload', upload), { status: 'queued', job_id: 'ing_native' });
    const submission = h.log.find(([name]) => name === 'long_ingest_async')[1];
    assert.equal(submission.space_id, 'billing-api');
    assert.equal(submission.documents[0].source_path, 'manual/facts.md');
    assert.equal(Buffer.from(submission.documents[0].content_base64, 'base64').toString(), await file.text());
    const { createHash } = await import('node:crypto');
    assert.equal(submission.documents[0].sha256, createHash('sha256').update(await file.text()).digest('hex'));
    assert.deepEqual(submission.options, { replace_existing: false });
    assert.equal((await h.controller.act('longUpload', upload)).status, 'unknown');
    assert.equal((await h.controller.act('longUpload', { ...upload, sourcePath: ' manual/facts.md ' })).status, 'unknown');
    assert.equal(h.log.filter(([name]) => name === 'long_ingest_async').length, 1);
    assert.deepEqual(await h.controller.act('longCheckJob', { jobId: 'ing_native' }), { status: 'succeeded', job_id: 'ing_native' });
    assert.equal((await h.controller.act('longReindex')).status, 'ok');
    assert.equal((await h.controller.act('longReindex')).status, 'unknown');
    assert.equal(h.log.filter(([name]) => name === 'long_reindex').length, 1);
    capabilities.long_ingest_async = false;
    assert.equal((await h.controller.act('longUpload', { ...upload, sourcePath: 'another.md' })).status, 'unavailable');
    h.end();
  }
  // ── paging arithmetic: beyond 200, server offsets, no slicing of fetched rows ──
  {
    const h = harness();
    await h.controller.refresh();
    let state = h.store.getState();
    assert.equal(state.rows.length, 100); assert.equal(state.total, 250); assert.equal(state.more, true);
    assert.deepEqual(h.lists(), [{ space_id: 'billing-api', limit: 100, offset: 0, origin: 'document' }]);
    await h.store.loadMore(); await h.store.loadMore();
    state = h.store.getState();
    assert.equal(state.rows.length, 250); assert.equal(state.more, false);
    assert.deepEqual(h.lists().map(a => a.offset), [0, 100, 200]);
    assert.equal(new Set(state.rows.map(r => r.key)).size, 250);
    assert.ok(state.rows.every(r => r.origin.value === 'document'));
    assert.ok(h.lists().every(a => a.origin === 'document'));
    assert.equal(h.store.headerCounts(h.frame).documents, 250);
    assert.match(coverage({ loaded: 250, total: 250, partial: false, filtered: false, localActive: false }).text, /250 of 250 documents/);
    // A refresh re-reads the pages that were loaded, not only the first.
    const before = h.lists().length;
    await h.controller.refresh();
    assert.equal(h.lists().length - before, 3);
    assert.equal(h.store.getState().rows.length, 250);
    h.end();
    const archives = harness({ documents: catalogue(4).map(d => ({ ...d, origin: 'mid_archive' })) });
    await archives.controller.refresh();
    assert.equal(archives.store.getState().total, 0);
    assert.equal(archives.store.getState().rows.length, 0);
    assert.equal(archives.store.headerCounts(archives.frame).documents, 0);
    const archiveRead = await archives.controller.act('longDocumentGet', { id: 'd0' });
    assert.equal(readerResult(archiveRead.raw, 'd0').kind, 'not-found', 'documentary reads stay in the documentary corpus');
    archives.end();
  }

  // ── criteria are server arguments; late answers of an older epoch never apply ──
  {
    const first = deferred(), second = deferred();
    const h = harness({ gate: async (tool, args) => (tool !== 'long_document_list' ? undefined : args.query === 'f1' ? first.promise : args.query === 'f2' ? second.promise : undefined) });
    await h.controller.refresh();
    h.store.setQuery('f1');           // in flight
    await tick();
    h.store.setQuery('f2');           // latest wish, queued behind it
    await tick();
    first.resolve({ status: 'ok', count: 1, total_count: 1, limit: 100, offset: 0, documents: [catalogue(250)[1]] });
    await tick(); await tick();
    let state = h.store.getState();
    assert.equal(state.criteria.query, 'f2');
    assert.ok(!state.rows.some(r => r.id === 'd1' && state.rows.length === 1), 'the late "f1" answer is not shown while "f2" loads');
    assert.equal(state.busy, true);
    second.resolve({ status: 'ok', count: 1, total_count: 1, limit: 100, offset: 0, documents: [catalogue(250)[2]] });
    await tick(); await tick(); await tick();
    state = h.store.getState();
    assert.deepEqual(state.rows.map(r => r.id), ['d2']);
    assert.equal(state.busy, false);
    assert.equal(h.store.headerCounts(h.frame).documents, 250, 'a filtered total is never the space count');
    h.end();
  }
  {
    // Load more is dropped when the criteria changed while it was in flight.
    const gate = deferred();
    const h = harness({ gate: async (tool, args) => (tool === 'long_document_list' && args.offset === 100 && !args.status ? gate.promise : undefined) });
    await h.controller.refresh();
    const more = h.store.loadMore();
    await tick();
    h.store.showDocuments({ status: 'failed' });
    gate.resolve({ status: 'ok', count: 100, total_count: 250, limit: 100, offset: 100, documents: catalogue(250).slice(100, 200) });
    await more; await tick(); await tick();
    const state = h.store.getState();
    assert.equal(state.criteria.status, 'failed');
    assert.ok(state.rows.length > 0 && state.rows.every(r => r.status.value === 'failed'), 'no row of the superseded unfiltered page');
    h.end();
  }

  // ── deep link: criteria without touching the route; the next read uses them ──
  {
    const h = harness();
    h.store.showDocuments({ status: 'failed', origin: 'mid_archive' });    // before the module was ever read
    await h.controller.refresh();
    assert.deepEqual(h.frame.route, { tab: 'documents', tier: null });
    assert.equal(h.lists()[0].status, 'failed');
    assert.equal(h.lists()[0].origin, 'document');
    assert.equal(h.store.getState().criteria.origin, '');
    // A new query never rewrites the FilterBar's own chips (ids, incomplete conditions).
    const chips = [{ id: 'user-1', field: 'status', operator: 'is', values: ['failed'] }, { id: 'user-2', field: 'type', operator: 'is', values: [] }];
    h.store.setConditions([...chips, { id: 'obsolete-origin', field: 'origin', operator: 'is', values: ['mid_archive'] }]);
    h.store.setQuery('f1');
    await tick(); await tick();
    assert.deepEqual(h.store.getState().conditions, chips);
    assert.equal(h.store.getState().criteria.status, 'failed'); assert.equal(h.store.getState().criteria.query, 'f1');
    h.store.clearFilters();
    await tick(); await tick();
    assert.deepEqual(h.store.getState().conditions, []);
    assert.ok(h.lists().every(a => a.origin === 'document'), 'search/status/clear cannot change corpus');
    h.end();
  }

  // ── alerts act before the module was ever rendered: the criteria survive the first attach ──
  {
    const h = harness({ route: { tab: 'overview' } });
    await h.controller.refresh();
    assert.equal(h.lists().length, 0);
    assert.equal((await h.controller.act('longShowDocuments', { status: 'failed' })).status, 'ok');
    await h.controller.select('documents');
    assert.equal(h.lists().length, 1);
    assert.equal(h.lists()[0].status, 'failed', 'the first catalogue request carries the alert criteria');
    assert.equal(h.store.getState().criteria.status, 'failed'); assert.equal(h.store.getState().focusPending, true);
    assert.deepEqual(h.frame.route, { tab: 'documents', tier: null });
    h.end();
  }

  // ── refresh keeps every consumed page, also beyond ten, and across catalogue shifts ──
  {
    const h = harness({ documents: catalogue(1100) });
    await h.controller.refresh();
    for (let n = 0; n < 10; n += 1) await h.store.loadMore();
    assert.equal(h.store.getState().rows.length, 1100); assert.equal(h.store.getState().pages, 11);
    const before = h.lists().length;
    await h.controller.refresh();
    assert.equal(h.lists().length - before, 11, 'a manual refresh re-reads all eleven pages');
    assert.equal(h.store.getState().rows.length, 1100, 'nothing loaded is dropped');
    const calls = h.lists().length;
    await h.controller.refresh({ automatic: true });
    assert.equal(h.lists().length, calls, 'an automatic refresh of a deeply paged catalogue reads nothing');
    assert.equal(h.store.getState().rows.length, 1100);
    h.end();
  }
  {
    // Pages that overlap after a shift: the extent is the pages consumed, not rows / 100.
    const all = catalogue(300);
    const h = harness({ documents: all });
    h.state.answer = async (tool, args) => {
      if (tool !== 'long_document_list') return undefined;
      const start = { 0: 0, 100: 50, 200: 100 }[args.offset] ?? args.offset;
      const page = all.slice(start, start + args.limit);
      return { status: 'ok', count: page.length, total_count: 1000, limit: args.limit, offset: args.offset, documents: page };
    };
    await h.controller.refresh();
    await h.store.loadMore(); await h.store.loadMore();
    assert.equal(h.store.getState().pages, 3); assert.ok(h.store.getState().rows.length < 300);
    const before = h.lists().length;
    await h.controller.refresh();
    assert.equal(h.lists().length - before, 3);
    h.end();
  }

  // ── a skipped automatic refresh never supersedes work that is still in flight (R2-F1) ──
  {
    // 6+ pages loaded; a filter change is in flight when a timer refresh arrives.
    const release = deferred();
    let held = 0;
    const h = harness({ documents: catalogue(700), gate: async (tool, args) => (tool === 'long_document_list' && args.status === 'failed' && held++ === 0 ? release.promise : undefined) });
    await h.controller.refresh();
    for (let n = 0; n < 5; n += 1) await h.store.loadMore();
    assert.equal(h.store.getState().pages, 6); assert.equal(h.store.getState().rows.length, 600);
    h.store.setConditions([{ id: 'c', field: 'status', operator: 'is', values: ['failed'] }]);
    await tick();
    const calls = h.lists().length;
    const skipped = await h.controller.refresh({ automatic: true });
    assert.deepEqual(skipped, { follow: true }); assert.equal(h.lists().length, calls, 'the automatic refresh read nothing');
    release.resolve(undefined);
    await tick(); await tick(); await tick();
    const state = h.store.getState();
    assert.equal(state.criteria.status, 'failed');
    assert.ok(state.rows.length > 0 && state.rows.every(r => r.status.value === 'failed'), 'the filter result was not discarded by the skipped refresh');
    assert.equal(state.load, 'ready'); assert.equal(state.busy, false); assert.equal(state.loadedCriteria.status, 'failed');
    h.end();
  }
  {
    // A "load more" in flight when a timer refresh arrives keeps its page.
    const release = deferred();
    let held = 0;
    const h = harness({ documents: catalogue(800), gate: async (tool, args) => (tool === 'long_document_list' && args.offset === 600 && held++ === 0 ? release.promise : undefined) });
    await h.controller.refresh();
    for (let n = 0; n < 5; n += 1) await h.store.loadMore();
    const more = h.store.loadMore();               // offset 600, held
    await tick();
    await h.controller.refresh({ automatic: true });
    release.resolve(undefined);
    await more; await tick();
    assert.equal(h.store.getState().rows.length, 700); assert.equal(h.store.getState().pages, 7);
    h.end();
  }
  {
    // Rows that do not belong to the current criteria (the filter read failed) are re-read, not kept.
    let fail = true;
    const h = harness({ documents: catalogue(700) });
    h.state.answer = async (tool, args) => (tool === 'long_document_list' && args.status === 'failed' && fail ? { status: 'error', message: 'boom' } : undefined);
    await h.controller.refresh();
    for (let n = 0; n < 5; n += 1) await h.store.loadMore();
    h.store.setConditions([{ id: 'c', field: 'status', operator: 'is', values: ['failed'] }]);
    await tick(); await tick(); await tick();
    assert.equal(h.store.getState().load, 'stale');
    fail = false;
    await h.controller.refresh({ automatic: true });
    const state = h.store.getState();
    assert.ok(state.rows.length > 0 && state.rows.every(r => r.status.value === 'failed'), 'the unstable catalogue was re-read for the current criteria');
    h.end();
  }
  {
    // R3-F1: "load more" after a failed criteria change never pages the old rows under the new criteria.
    let fail = true;
    const h = harness({ documents: catalogue(700) });
    h.state.answer = async (tool, args) => (tool === 'long_document_list' && args.status === 'failed' && fail ? { status: 'error', message: 'boom' } : undefined);
    await h.controller.refresh();
    for (let n = 0; n < 5; n += 1) await h.store.loadMore();
    assert.equal(h.store.getState().rows.length, 600); assert.equal(h.store.getState().more, true);
    h.store.setConditions([{ id: 'c', field: 'status', operator: 'is', values: ['failed'] }]);
    await tick(); await tick(); await tick();
    assert.equal(h.store.getState().load, 'stale'); assert.equal(h.store.getState().rows.length, 600, 'the old rows stay, marked stale');
    fail = false;
    const calls = h.lists().length;
    await h.store.loadMore();
    const last = h.lists().slice(calls);
    assert.deepEqual(last.map(a => [a.status, a.offset]), [['failed', 0]], 'restarted from offset zero under the new criteria');
    const state = h.store.getState();
    assert.ok(state.rows.length > 0 && state.rows.every(r => r.status.value === 'failed'), 'no row of the old criteria remains');
    assert.equal(state.total, state.rows.length); assert.equal(state.load, 'ready'); assert.equal(state.loadedCriteria.status, 'failed');
    h.end();
  }

  // ── chronological sort is the default and never trusts the namespace order of the server ──
  {
    const mixed = normalizePage({ status: 'ok', count: 3, total_count: 3, limit: 100, offset: 0, documents: [
      { ...catalogue(1)[0], document_id: 'direct-old', origin: 'document', ingested_at: '2026-01-05T00:00:00Z' },
      { ...catalogue(1)[0], document_id: 'archive-new', origin: 'mid_archive', ingested_at: '2026-10-20T00:00:00Z' },
      { ...catalogue(1)[0], document_id: 'direct-mid', origin: 'document', ingested_at: '2026-05-01T00:00:00Z' },
    ] }, { offset: 0 }).rows;
    assert.deepEqual(visibleRows(mixed).map(r => r.id), ['archive-new', 'direct-mid', 'direct-old']);
    assert.deepEqual(visibleRows(mixed, { sort: { key: 'ingested', order: 'asc' } }).map(r => r.id), ['direct-old', 'direct-mid', 'archive-new']);
  }

  // ── only the Documents tab triggers a document read: not SHORT, MID, LONG (Memory Vault) nor any other tab ──
  {
    const h = harness();
    for (const [tab, tier] of [['memory', 'short'], ['memory', 'mid'], ['memory', 'long'], ['overview'], ['activity']]) {
      await h.controller.select(tab, tier);
      assert.equal(h.lists().length, 0, `${tab}/${tier} never reads documents`);
    }
    await h.controller.select('documents');
    assert.equal(h.lists().length, 1);
    h.end();
  }

  // An unbound catalogue is uninspected, not a successful empty inventory.
  {
    const waiting = { status: 'not_configured', code: 'long_not_bound' };
    assert.equal(normalizePage(waiting, { offset: 0 }).kind, 'waiting');
    for (const answer of [{ status: 'not_configured' }, { status: 'error', code: 'long_not_bound' }]) {
      assert.equal(normalizePage(answer, { offset: 0 }).kind, 'error');
    }
    const h = harness();
    h.state.answer = async tool => tool === 'long_document_list' ? waiting : undefined;
    await h.controller.refresh();
    assert.equal(h.store.getState().load, 'waiting');
    assert.equal(h.store.getState().hasLoaded, false);
    assert.equal(h.store.headerCounts(h.frame).documents, null);
    h.state.answer = null;
    await h.controller.refresh();
    assert.equal(h.store.getState().rows.length, 100);
    h.state.answer = async tool => tool === 'long_document_list' ? waiting : undefined;
    await h.store.loadMore();
    assert.equal(h.store.getState().load, 'waiting');
    assert.equal(h.store.getState().rows.length, 0);
    assert.equal(h.store.getState().total, null);
    await h.controller.refresh();
    assert.equal(h.store.getState().load, 'waiting');
    assert.equal(h.store.getState().rows.length, 0);
    assert.equal(h.store.getState().total, null);
    assert.equal(h.store.headerCounts(h.frame).documents, null);
    h.end();
  }

  // ── fail closed: malformed, inconsistent or failed answers are never an empty catalogue ──
  {
    const bad = [
      { status: 'ok', documents: null }, { status: 'error', message: 'x' },
      { status: 'ok', count: 2, total_count: 2, limit: 100, offset: 0, documents: [catalogue(1)[0]] },
      { status: 'ok', count: 1, total_count: 0, limit: 100, offset: 0, documents: [catalogue(1)[0]] },
      { status: 'ok', count: 1, total_count: 1, limit: 50, offset: 0, documents: [catalogue(1)[0]] },
      { status: 'ok', count: 1, total_count: 1, limit: 100, offset: 100, documents: [catalogue(1)[0]] },
      { status: 'ok', count: 1, total_count: '1', limit: 100, offset: 0, documents: [catalogue(1)[0]] },
    ];
    for (const answer of bad) assert.equal(normalizePage(answer, { offset: 0 }).kind, 'error', JSON.stringify(answer));
    assert.equal(normalizePage({ status: 'error', message: "Access denied to space 'x'" }, { offset: 0 }).kind, 'denied');
    const h = harness();
    await h.controller.refresh();
    h.state.answer = async tool => (tool === 'long_document_list' ? { status: 'error', message: 'private body' } : undefined);
    await assert.rejects(h.controller.refresh());
    const state = h.store.getState();
    assert.equal(state.load, 'stale'); assert.equal(state.rows.length, 100, 'the last reading stays, marked stale');
    // A partial answer that returned nothing is not an empty catalogue either.
    h.state.answer = async tool => (tool === 'long_document_list'
      ? { status: 'ok', partial: true, warnings: [{ message: 'archive down' }], count: 0, total_count: 0, limit: 100, offset: 0, documents: [] } : undefined);
    await h.controller.refresh().catch(() => {});
    assert.equal(h.store.getState().rows.length, 100); assert.equal(h.store.getState().load, 'stale');
    // Refusal clears everything.
    h.state.answer = async tool => (tool === 'long_document_list' ? { status: 'error', message: "Access denied to space 'billing-api'" } : undefined);
    await assert.rejects(h.controller.refresh());
    assert.equal(h.store.getState().load, 'denied'); assert.equal(h.store.getState().rows.length, 0);
    assert.equal(h.store.headerCounts(h.frame).documents, null);
    h.end();
  }
  {
    const h = harness({ documents: [] });
    await h.controller.refresh();
    const state = h.store.getState();
    assert.equal(state.load, 'ready'); assert.equal(state.total, 0); assert.equal(state.hasLoaded, true);
    assert.equal(h.frame.sections.longDocuments.status, 'empty');
    h.end();
  }

  // ── provenance comes from the server's origin field, never from the path ──
  {
    const rows = normalizePage({ status: 'ok', count: 3, total_count: 3, limit: 100, offset: 0, documents: [
      { ...catalogue(2)[1], source_path: 'mid-archive/spoof/f1.md', origin: 'document' },
      { ...catalogue(1)[0], document_id: 'm', source_path: 'docs/plain.md', origin: 'mid_archive' },
      { ...catalogue(1)[0], document_id: 'u', origin: '<img>' },
    ] }, { offset: 0 }).rows;
    assert.deepEqual(rows.map(r => r.origin.value), ['document', 'mid_archive', '']);
    assert.equal(rows[2].origin.known, false); assert.equal(rows[2].origin.label, 'Unknown origin');
    assert.equal(originOf(undefined).label, 'Origin not reported');
    assert.equal(originOf('constructor').known, false);
  }

  // ── a catalogue that shifts between pages never duplicates a row ──
  {
    const all = normalizePage({ status: 'ok', count: 3, total_count: 9, limit: 100, offset: 0, documents: catalogue(3) }, { offset: 0 });
    const shifted = normalizePage({ status: 'ok', count: 2, total_count: 9, limit: 100, offset: 3, documents: catalogue(5).slice(2, 4) }, { offset: 3 });
    assert.deepEqual(mergePage(all.rows, shifted).map(r => r.id), ['d0', 'd1', 'd2', 'd3']);
  }

  // ── #2699: archives group per compaction, keyed by the capture folder, newest first in the server's order ──
  {
    const archive = (id, folder, at) => ({ ...catalogue(1)[0], document_id: id, filename: `${id}.md`, origin: 'mid_archive',
      source_path: folder ? `mid-archive/billing-api/${folder}/bank/${id}.md` : `archives/${id}.md`, captured_at: at });
    const page = normalizePage({ status: 'ok', count: 8, total_count: 8, limit: 100, offset: 0, documents: [
      archive('a1', '20261117T154412Z', '2026-11-17T15:44:12Z'), archive('a2', '20261117T154412Z', '2026-11-17T15:44:12Z'),
      // Two compactions in the same minute stay separate: the capture folder is the key, not the displayed time.
      archive('b1', '20261117T154401Z', '2026-11-17T15:44:01Z'),
      // A row of an earlier group that the server lists later joins its group; group order is first appearance.
      archive('a3', '20261117T154412Z', '2026-11-17T15:44:12Z'),
      // Same capture time in another folder: still another compaction.
      archive('c1', '20261117T154412Z-2', '2026-11-17T15:44:12Z'),
      // No capture folder: the capture time keys the group, and a missing time is one unknown group.
      archive('d1', '', '2026-11-10T09:00:00Z'), archive('d2', '', '2026-11-10T09:00:00Z'), archive('e1', '', null),
    ] }, { offset: 0 });
    assert.equal(page.kind, 'ok');
    const groups = byCompaction(page.rows);
    assert.deepEqual(groups.map(group => group.key), ['20261117T154412Z', '20261117T154401Z', '20261117T154412Z-2', '2026-11-10T09:00:00Z', 'unknown']);
    assert.deepEqual(groups.map(group => group.rows.map(row => row.id)), [['a1', 'a2', 'a3'], ['b1'], ['c1'], ['d1', 'd2'], ['e1']]);
    assert.deepEqual(groups.map(group => group.capturedAt), ['2026-11-17T15:44:12Z', '2026-11-17T15:44:01Z', '2026-11-17T15:44:12Z', '2026-11-10T09:00:00Z', '']);
    // A spoofed document path without a capture folder segment does not invent a compaction.
    assert.deepEqual(byCompaction(normalizePage({ status: 'ok', count: 1, total_count: 1, limit: 100, offset: 0,
      documents: [{ ...archive('s1', '', '2026-11-01T00:00:00Z'), source_path: 'mid-archive/spoofed.md' }] }, { offset: 0 }).rows)
      .map(group => group.key), ['2026-11-01T00:00:00Z']);
    assert.deepEqual(byCompaction([]), []);
  }

  // ── #2769: the Space refresh (explicit and automatic) refreshes the archive list already shown, never one not shown;
  //    loaded pages, the open archive and the list are kept, and identity guards are unchanged ──
  {
    const archiveRows = count => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded', document_id: `a${i}`, filename: `a${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/2026111${i}T000000Z/bank/a${i}.md`, captured_at: `2026-11-1${i}T00:00:00Z` }));
    const documents = archiveRows(5);
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    const ids = () => h.store.getState().rows.map(row => row.id);
    // Not shown yet: the Space refresh reads nothing for it (the shelf's own first read is the fresh one).
    await h.controller.refresh();
    assert.equal(h.lists().length, 0);
    assert.equal(h.frame.sections.longArchives.status, 'ready');
    // Shown: its first page, then "Load more", then an archive opened.
    await h.store.loadFirst(); await h.store.loadMore();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3']);
    assert.equal(h.store.getState().pages, 2);
    h.store.open(h.store.getState().rows[1]);
    await tick(); await tick();
    assert.equal(h.store.getState().reader.status, 'ok');
    const reader = h.store.getState().reader, gets = () => h.log.filter(([tool]) => tool === 'long_document_get').length, read = gets();
    // An unchanged list: the explicit refresh re-reads exactly the pages consumed.
    let before = h.lists().length;
    await h.controller.refresh();
    assert.deepEqual(h.lists().slice(before).map(args => [args.offset, args.origin]), [[0, 'mid_archive'], [2, 'mid_archive']]);
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3']);
    // A compaction ended meanwhile: the explicit refresh shows it in its place and reads on through the last archive
    // loaded (a3, pushed to a third page), so no loaded archive leaves the list (R1-F2).
    documents.unshift({ ...archiveRows(1)[0], document_id: 'n1', filename: 'n1.md', captured_at: '2026-11-18T00:00:00Z' });
    before = h.lists().length;
    await h.controller.refresh();
    assert.deepEqual(h.lists().slice(before).map(args => [args.offset, args.origin]), [[0, 'mid_archive'], [2, 'mid_archive'], [4, 'mid_archive']]);
    assert.deepEqual(ids(), ['n1', 'a0', 'a1', 'a2', 'a3', 'a4']);
    assert.equal(h.store.getState().pages, 3);
    assert.equal(h.store.getState().more, false);
    assert.equal(h.store.getState().load, 'ready');
    assert.equal(h.store.getState().reader, reader);          // the open archive is the same object: not closed, not re-read
    assert.equal(gets(), read);
    // Auto-refresh does the same.
    documents.unshift({ ...archiveRows(1)[0], document_id: 'n2', filename: 'n2.md', captured_at: '2026-11-19T00:00:00Z' });
    before = h.lists().length;
    await h.controller.refresh({ automatic: true });
    assert.equal(h.lists().length - before, 4);
    assert.deepEqual(ids(), ['n2', 'n1', 'a0', 'a1', 'a2', 'a3', 'a4']);
    // A refresh that fails or is refused keeps the list readable and marks it possibly out of date.
    for (const answer of [{ status: 'error', message: 'list down' }, { status: 'error', code: 'access_denied', message: "Access denied to space 'billing-api'" }]) {
      h.state.answer = tool => (tool === 'long_document_list' ? answer : undefined);
      await h.controller.refresh().catch(() => {});
      assert.deepEqual(ids(), ['n2', 'n1', 'a0', 'a1', 'a2', 'a3', 'a4']);
      assert.equal(h.store.getState().load, 'stale');
      assert.equal(h.store.getState().hasLoaded, true);
      assert.equal(h.store.getState().reader, reader);
      h.state.answer = null;
      await h.controller.refresh();
      assert.equal(h.store.getState().load, 'ready');
    }
    // Another tier, then the shelf left (reset): the refresh reads nothing for the archives.
    before = h.lists().length;
    await h.controller.select('memory', 'mid');
    await h.controller.refresh();
    assert.equal(h.lists().length, before);
    await h.controller.select('memory', 'long');
    before = h.lists().length;
    h.store.reset();
    await h.controller.refresh();
    assert.equal(h.lists().length, before);
    // A mount that is no longer current reads nothing.
    await h.store.loadFirst();
    before = h.lists().length;
    h.end();
    await h.controller.refresh();
    assert.equal(h.lists().length, before);
  }

  // ── #2769 invariant (arbitration on the ticket): the archive list is the server's list read from the first page through
  //    the oldest archive loaded, or that list frozen; refresh, Auto-refresh and "Load more" are one read ──
  {
    const archiveRows = (count, prefix = 'a') => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const names = (prefix, from, to) => Array.from({ length: to - from }, (_, i) => `${prefix}${from + i}`);
    const documents = archiveRows(15);
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    const ids = () => h.store.getState().rows.map(row => row.id);
    const reads = async run => { const before = h.lists().length; await run(); return h.lists().slice(before).map(args => args.offset); };
    // "Load more" reads from the first page through the oldest archive loaded, then one page more: never at an offset.
    await h.store.loadFirst();
    assert.deepEqual(await reads(() => h.store.loadMore()), [0, 2]);
    assert.deepEqual(ids(), names('a', 0, 4));
    for (let page = 2; page < 7; page += 1) await h.store.loadMore();
    assert.deepEqual(ids(), names('a', 0, 14));
    assert.equal(h.store.getState().pages, 7);
    // R1-F1: beyond five pages, Auto-refresh still reads the list and shows each new compaction first, every archive kept.
    for (const [fresh, through] of [['n1', 8], ['n2', 9]]) {
      documents.unshift({ ...archiveRows(1, fresh)[0], document_id: fresh });
      assert.deepEqual(await reads(() => h.controller.refresh({ automatic: true })), Array.from({ length: through }, (_, i) => i * 2));
      assert.equal(ids()[0], fresh);
      assert.ok(names('a', 0, 14).every(id => ids().includes(id)), 'every archive loaded is kept');
    }
    const shown = ids();
    assert.deepEqual(shown, ['n2', 'n1', ...names('a', 0, 15)]);
    // More arrivals than the budget (five pages past those loaded): nothing is merged, the list is frozen as shown.
    documents.unshift(...archiveRows(20, 'm'));
    const pages = h.store.getState().pages;
    assert.deepEqual(await reads(() => h.controller.refresh({ automatic: true })), Array.from({ length: pages + 5 }, (_, i) => i * 2));
    assert.deepEqual(ids(), shown);
    assert.equal(h.store.getState().load, 'stale');
    assert.equal(h.store.getState().more, false);
    assert.equal(h.frame.sections.longArchives.status, 'partial');
    // Frozen: "Load more" is not offered and reads nothing.
    assert.deepEqual(await reads(() => h.store.loadMore()), []);
    assert.deepEqual(ids(), shown);
    // Frozen, then Retry: the first page, current again. An Auto-refresh that comes while Retry is still reading does not
    // supersede it: it reads nothing, and Retry's answer is shown (R4-F2 of #2771).
    const held = deferred();
    let hold = true;
    h.state.answer = async (tool, args) => { if (hold && tool === 'long_document_list' && args.offset === 0) { hold = false; await held.promise; } };
    const retry = h.store.loadFirst();
    await tick();
    assert.deepEqual(await reads(() => h.controller.refresh({ automatic: true })), []);
    held.resolve();
    await retry;
    h.state.answer = null;
    assert.deepEqual(ids(), ['m0', 'm1']);
    assert.equal(h.store.getState().load, 'ready');
    assert.equal(h.store.getState().more, true);
    // Arrivals between two "Load more" without any refresh: the second one reads through the oldest archive loaded (m3),
    // so the list is the server's own, in its order, with nothing appended out of place (R3-F1 of #2771).
    // A "Load more" still reading is not superseded by an Auto-refresh either: the refresh reads nothing, "Load more" lands.
    const more = deferred();
    hold = true;
    h.state.answer = async (tool, args) => { if (hold && tool === 'long_document_list' && args.offset === 2) { hold = false; await more.promise; } };
    const loading = h.store.loadMore();
    await tick();
    assert.deepEqual(await reads(() => h.controller.refresh({ automatic: true })), []);
    more.resolve();
    await loading;
    h.state.answer = null;
    assert.deepEqual(ids(), names('m', 0, 4));
    documents.unshift(...archiveRows(8, 'p'));
    assert.deepEqual(await reads(() => h.store.loadMore()), [0, 2, 4, 6, 8, 10, 12]);
    assert.deepEqual(ids(), [...names('p', 0, 8), ...names('m', 0, 6)]);
    // A failed page in the middle of a read: nothing is merged, the list is frozen; the next read that succeeds shows it.
    documents.unshift({ ...archiveRows(1, 'q')[0], document_id: 'q0' });
    const before = ids();
    h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === 4 ? { status: 'error', message: 'page down' } : undefined);
    assert.deepEqual(await reads(() => h.controller.refresh().catch(() => {})), [0, 2, 4]);
    assert.deepEqual(ids(), before);
    assert.equal(h.store.getState().load, 'stale');
    assert.equal(h.store.getState().more, false);
    h.state.answer = null;
    await h.controller.refresh();
    assert.deepEqual(ids(), ['q0', ...names('p', 0, 8), ...names('m', 0, 7)]);   // whole pages: m6 shares the page of m5
    assert.equal(h.store.getState().load, 'ready');
    assert.equal(h.store.getState().more, true);
    // A page that only seems to end the list (partial and empty, or empty short of the total) is not the confirmed end: the
    // boundary was not read, so the list is frozen as shown, not cut short (R4-F1 of #2771).
    for (const page of [{ partial: true, warnings: ['archive partly unavailable'] }, {}]) {
      const shown = ids();
      h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === 4
        ? { status: 'ok', space_id: 'billing-api', count: 0, total_count: 40, limit: args.limit, offset: args.offset, documents: [], ...page } : undefined);
      await h.controller.refresh().catch(() => {});
      assert.deepEqual(ids(), shown);
      assert.equal(h.store.getState().load, 'stale');
      assert.equal(h.store.getState().more, false);
      h.state.answer = null;
      await h.controller.refresh();
      assert.deepEqual(ids(), shown);
      assert.equal(h.store.getState().load, 'ready');
    }
    // A refused read freezes it the same way.
    h.state.answer = tool => (tool === 'long_document_list' ? { status: 'error', code: 'access_denied', message: "Access denied to space 'billing-api'" } : undefined);
    await h.controller.refresh().catch(() => {});
    assert.deepEqual(ids(), ['q0', ...names('p', 0, 8), ...names('m', 0, 7)]);
    assert.equal(h.store.getState().load, 'stale');
    h.state.answer = null;
    await h.controller.refresh();
    // Accepted residual of the contract (correction on #2769): the boundary is the literal key of the oldest archive loaded.
    // An archive removed before the boundary leaves the list at the next successful read.
    documents.splice(documents.findIndex(row => row.document_id === 'm2'), 1);
    assert.deepEqual(await reads(() => h.controller.refresh()), [0, 2, 4, 6, 8, 10, 12, 14]);
    assert.deepEqual(ids(), ['q0', ...names('p', 0, 8), 'm0', 'm1', ...names('m', 3, 8)]);
    assert.equal(h.store.getState().load, 'ready');
    // An unchanged list: exactly the pages loaded are read again.
    assert.deepEqual(await reads(() => h.controller.refresh({ automatic: true })), [0, 2, 4, 6, 8, 10, 12, 14]);
    assert.deepEqual(ids(), ['q0', ...names('p', 0, 8), 'm0', 'm1', ...names('m', 3, 8)]);
    // The boundary archive itself (m7) removed, the end of the catalogue farther than the budget: the read goes on, cannot
    // read it within five pages past those loaded, and the list is frozen as shown until Retry.
    const frozen = ids();
    documents.splice(documents.findIndex(row => row.document_id === 'm7'), 1);
    assert.deepEqual(await reads(() => h.controller.refresh()), Array.from({ length: 13 }, (_, i) => i * 2));
    assert.deepEqual(ids(), frozen);
    assert.equal(h.store.getState().load, 'stale');
    assert.equal(h.store.getState().more, false);
    await h.store.loadFirst();
    assert.deepEqual(ids(), ['q0', 'p0']);
    assert.equal(h.store.getState().load, 'ready');
    h.end();
  }
  {
    const archiveRows = (count, prefix = 'a') => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const documents = archiveRows(6);
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    const ids = () => h.store.getState().rows.map(row => row.id);
    await h.store.loadFirst(); await h.store.loadMore(); await h.store.loadMore();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3', 'a4', 'a5']);
    // The boundary archive itself (a5) removed, the end of the catalogue within the budget: the read is complete, shown.
    documents.pop();
    await h.controller.refresh();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3', 'a4']);
    assert.equal(h.store.getState().load, 'ready');
    // Within one read, an archive arriving during the read can only repeat a row, kept once by its key.
    let once = true;
    h.state.answer = (tool, args) => { if (tool === 'long_document_list' && args.offset === 2 && once) { once = false; documents.unshift(...archiveRows(1, 'x')); } };
    await h.controller.refresh();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3', 'a4']);
    assert.equal(new Set(ids()).size, ids().length);
    await h.controller.refresh();
    assert.deepEqual(ids(), ['x0', 'a0', 'a1', 'a2', 'a3', 'a4']);
    // A removal during the read can skip one row for that read only; the next read shows it again.
    once = true;
    h.state.answer = (tool, args) => { if (tool === 'long_document_list' && args.offset === 2 && once) { once = false; documents.shift(); } };
    await h.controller.refresh();
    assert.deepEqual(ids(), ['x0', 'a0', 'a2', 'a3', 'a4']);
    h.state.answer = null;
    await h.controller.refresh();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3', 'a4']);
    assert.equal(h.store.getState().load, 'ready');
    h.end();
  }

  // ── #2769 state table (contract points 6 to 11 on the ticket): every trigger in every state of a pending read, and every
  //    page outcome by kind of read. Cells already covered above are not repeated; the PR body maps each cell to its case ──
  {
    const archiveRows = (count, prefix = 'a') => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const documents = archiveRows(9);
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    const ids = () => h.store.getState().rows.map(row => row.id);
    const reads = async run => { const before = h.lists().length; await run(); return h.lists().slice(before).map(args => args.offset); };
    // Holds the next catalogue page until released; every other call answers normally.
    const hold = () => {
      const gate = deferred(); let armed = true;
      h.state.answer = async tool => { if (armed && tool === 'long_document_list') { armed = false; await gate.promise; } };
      return () => { gate.resolve(); };
    };
    const settle = async () => { await tick(); await tick(); h.state.answer = null; };
    const auto = () => h.controller.refresh({ automatic: true });
    const explicit = () => h.controller.refresh();
    const page = (offset, extra) => ({ status: 'ok', space_id: 'billing-api', count: 0, total_count: documents.length, limit: 2, offset, documents: [], ...extra });

    // Not shown: Auto-refresh reads nothing either.
    assert.deepEqual(await reads(auto), []);
    // First read pending: Auto-refresh, the Refresh button and a second first read (Retry) read nothing.
    let release = hold();
    const first = h.store.loadFirst();
    await tick();
    assert.deepEqual(await reads(async () => { await auto(); await explicit(); void h.store.loadFirst(); await tick(); }), []);
    release(); await first; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);

    // Refresh button pending: "Load more" and Retry are not run; an Auto-refresh joins the Space refresh in flight (point 8).
    release = hold();
    const pendingExplicit = explicit();
    await tick();
    assert.equal(h.store.getState().busy, true);
    assert.deepEqual(await reads(async () => { void h.store.loadMore(); void h.store.loadFirst(); void auto(); await tick(); }), []);
    release(); await pendingExplicit; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);
    assert.equal(h.store.getState().busy, false);

    // Auto-refresh pending: the shelf is not busy; "Load more" runs and supersedes it, and the automatic answer is dropped.
    release = hold();
    const pendingAuto = auto();
    await tick();
    assert.equal(h.store.getState().busy, false);
    await h.store.loadMore();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3']);
    release(); await pendingAuto; await settle();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3']);
    // Auto-refresh pending: Retry ("Refresh the catalogue") runs and supersedes it the same way.
    release = hold();
    const pendingAuto2 = auto();
    await tick();
    await h.store.refresh();
    assert.deepEqual(ids(), ['a0', 'a1']);
    release(); await pendingAuto2; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);
    assert.equal(h.store.getState().load, 'ready');

    // "Load more" pending: the Refresh button skips the archive list (the other sections still refresh), Retry and a second
    // "Load more" are not run.
    release = hold();
    const pendingMore = h.store.loadMore();
    await tick();
    const before = h.log.length;
    assert.deepEqual(await reads(async () => { await explicit(); void h.store.loadFirst(); void h.store.loadMore(); await tick(); }), []);
    assert.ok(h.log.slice(before).some(([tool]) => tool === 'space_info'), 'the other sections were refreshed');
    release(); await pendingMore; await settle();
    assert.deepEqual(ids(), ['a0', 'a1', 'a2', 'a3']);

    // Retry pending: the Refresh button skips the archive list, "Load more" and a second Retry are not run.
    release = hold();
    const pendingRetry = h.store.loadFirst();
    await tick();
    assert.deepEqual(await reads(async () => { await explicit(); void h.store.loadMore(); void h.store.loadFirst(); await tick(); }), []);
    release(); await pendingRetry; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);

    // Boundary reads: a partial page, even a non-empty one, is incomplete; nothing is merged, the list is frozen.
    for (const [run, at] of [[explicit, 0], [auto, 0], [() => h.store.loadMore(), 2]]) {
      await h.store.loadFirst();
      const shown = ids();
      h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === at
        ? page(at, { count: 1, documents: [documents[at]], partial: true, warnings: ['archive partly unavailable'] }) : undefined);
      await run();
      h.state.answer = null;
      assert.deepEqual(ids(), shown);
      assert.equal(h.store.getState().load, 'stale');
      assert.equal(h.store.getState().more, false);
    }
    // Boundary reads: LONG not ready, and a failed page during "Load more", freeze the list the same way.
    for (const [answer, run, at] of [[{ status: 'not_configured', code: 'long_not_bound', space_id: 'billing-api' }, explicit, 0],
      [{ status: 'error', message: 'page down' }, () => h.store.loadMore(), 2]]) {
      await h.store.loadFirst();
      const shown = ids();
      h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === at ? answer : undefined);
      await run().catch(() => {});
      h.state.answer = null;
      assert.deepEqual(ids(), shown);
      assert.equal(h.store.getState().load, 'stale');
      assert.equal(h.store.getState().more, false);
    }

    // Page-one reads (first read, Retry) keep the delivered behaviour: a partial first page is shown with its notice.
    h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === 0
      ? page(0, { count: 1, documents: [documents[0]], partial: true, warnings: ['archive partly unavailable'] }) : undefined);
    await h.store.loadFirst();
    h.state.answer = null;
    assert.deepEqual(ids(), ['a0']);
    assert.equal(h.store.getState().partial, true);
    assert.equal(h.store.getState().load, 'ready');

    // First read failed: Auto-refresh reads the first page without marking the shelf busy (no "Loading" over the error).
    h.store.reset();
    h.state.answer = tool => (tool === 'long_document_list' ? { status: 'error', message: 'list down' } : undefined);
    await h.store.loadFirst();
    h.state.answer = null;
    assert.equal(h.store.getState().load, 'error');
    // A partial page, empty or not, after a failed first read merges nothing either: the error stays, with no list (round 5).
    for (const run of [auto, explicit]) for (const shown of [[], [documents[0]]]) {
      h.state.answer = (tool, args) => (tool === 'long_document_list'
        ? page(args.offset, { count: shown.length, documents: shown, partial: true, warnings: ['archive partly unavailable'] }) : undefined);
      await run();
      h.state.answer = null;
      assert.equal(h.store.getState().load, 'error');
      assert.deepEqual(h.store.getState().rows, []);
      assert.equal(h.store.getState().hasLoaded, false);
      assert.equal(h.store.getState().busy, false);
    }
    release = hold();
    const recovering = auto();
    await tick();
    assert.equal(h.store.getState().busy, false);
    assert.equal(h.store.getState().load, 'error');
    release(); await recovering; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);
    assert.equal(h.store.getState().load, 'ready');

    // The tab left while a read is pending: its answer is dropped, the list stays not shown.
    for (const run of [auto, explicit, () => h.store.loadMore(), () => h.store.loadFirst()]) {
      await h.store.loadFirst();
      release = hold();
      const pending = run();
      await tick();
      h.store.reset();
      release(); await pending; await settle();
      assert.equal(h.store.getState().load, 'idle');
      assert.deepEqual(ids(), []);
    }
    // The tab left and shown again while a read is still pending: the list shown again is read (round 5). A first read
    // or Retry still pending is read again once it settles.
    for (const run of [auto, explicit, () => h.store.loadMore(), () => h.store.loadFirst()]) {
      await h.store.loadFirst();
      release = hold();
      const pending = run();
      await tick();
      h.store.reset();
      const shownAgain = h.store.loadFirst();
      release(); await pending; await shownAgain; await settle();
      assert.deepEqual(ids(), ['a0', 'a1']);
      assert.equal(h.store.getState().load, 'ready');
    }
    // An answer of the list left behind never clears the busy of a read of the list shown again: "Load more" and Retry stay
    // unavailable while the Refresh button's read is pending (point 9).
    await h.store.loadFirst();
    release = hold();
    const leftBehind = h.store.loadMore();
    await tick();
    h.store.reset();
    await h.store.loadFirst();
    // Holds the new read's first page only: the read left behind has passed it and reads on.
    const firstPage = deferred(); let armed = true;
    h.state.answer = async (tool, args) => { if (armed && tool === 'long_document_list' && args.offset === 0) { armed = false; await firstPage.promise; } };
    const shownRefresh = explicit();
    await tick();
    assert.equal(h.store.getState().busy, true);
    release(); await leftBehind; await tick();
    assert.equal(h.store.getState().busy, true);
    firstPage.resolve(); await shownRefresh; await settle();
    assert.deepEqual(ids(), ['a0', 'a1']);
    assert.equal(h.store.getState().busy, false);
    // Space or session rebound while a read is pending: the answer never crosses identities.
    await h.store.loadFirst();
    release = hold();
    const crossing = explicit();
    await tick();
    const other = harness({ spaceId: 'other-space', documents: [] });
    h.store.attach({ identity: { view: 'space-detail', spaceId: 'other-space', sessionGeneration: 1, epoch: 1 }, route: other.controller.snapshot().route, refresh() {}, act: other.controller.act });
    release(); await crossing.catch(() => {}); await settle();
    assert.deepEqual(ids(), []);
    assert.equal(h.store.getState().hasLoaded, false);
    h.end(); other.end();
  }

  // ── #2769 round 6: "Load more" whose boundary is read on the last page of its budget, with no page past it, is
  //    incomplete: the list is frozen as shown (points 3 and 4) ──
  {
    const archiveRows = (count, prefix) => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const documents = archiveRows(4, 'a');
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    await h.store.loadFirst();
    assert.deepEqual(h.store.getState().rows.map(row => row.id), ['a0', 'a1']);
    documents.unshift(...archiveRows(12, 'n'));
    const before = h.lists().length;
    await h.store.loadMore();
    // Seven pages (one loaded, five past it, one for "Load more"): a1 is read on the seventh, a2 and a3 never.
    assert.deepEqual(h.lists().slice(before).map(args => args.offset), [0, 2, 4, 6, 8, 10, 12]);
    assert.deepEqual(h.store.getState().rows.map(row => row.id), ['a0', 'a1']);
    assert.equal(h.store.getState().load, 'stale');
    assert.equal(h.store.getState().more, false);
    h.end();
  }

  // ── #2769 round 7: "Load more" whose page past the boundary is empty but short of the total does not confirm the end:
  //    the read is incomplete and the list is frozen as shown, with its Retry (point 6) ──
  {
    const archiveRows = (count, prefix) => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const documents = archiveRows(20, 'a');
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    await h.store.loadFirst();
    assert.deepEqual(h.store.getState().rows.map(row => row.id), ['a0', 'a1']);
    h.state.answer = (tool, args) => (tool === 'long_document_list' && args.offset === 2
      ? { status: 'ok', space_id: 'billing-api', limit: args.limit, offset: args.offset, count: 0, documents: [], total_count: 20 } : undefined);
    const before = h.lists().length;
    await h.store.loadMore();
    assert.deepEqual(h.lists().slice(before).map(args => args.offset), [0, 2]);
    assert.deepEqual(h.store.getState().rows.map(row => row.id), ['a0', 'a1']);
    assert.equal(h.store.getState().load, 'stale');
    assert.equal(h.store.getState().more, false);
    assert.equal(h.store.getState().busy, false, 'the stale banner\'s Retry is enabled');
    // Retry reads the first page again and the list is current.
    h.state.answer = null;
    await h.store.loadFirst();
    assert.deepEqual(h.store.getState().rows.map(row => row.id), ['a0', 'a1']);
    assert.equal(h.store.getState().load, 'ready');
    assert.equal(h.store.getState().more, true);
    h.end();
  }

  // ── #2769 point 12: the guarantee holds for reads during which fewer archives arrive than one page holds. A burst of a
  //    full page or more between two page requests of the same read is outside it: that page answers with new archives
  //    in old positions. The next successful read from page one corrects it ──
  {
    const archiveRows = (count, prefix) => Array.from({ length: count }, (_, i) => ({ ...catalogue(1)[0], ingestion_status: 'succeeded',
      document_id: `${prefix}${i}`, filename: `${prefix}${i}.md`, origin: 'mid_archive',
      source_path: `mid-archive/billing-api/${prefix}${i}/bank/${prefix}${i}.md`, captured_at: '2026-10-10T00:00:00Z' }));
    const documents = archiveRows(6, 'a');
    const h = harness({ origin: 'mid_archive', pageLimit: 2, route: { tab: 'memory', tier: 'long' }, documents });
    const ids = () => h.store.getState().rows.map(row => row.id);
    await h.store.loadFirst();
    // "Load more" reads page one (a0, a1), then three archives arrive before its page past the boundary.
    h.state.answer = (tool, args) => { if (tool === 'long_document_list' && args.offset === 2) { h.state.answer = null; documents.unshift(...archiveRows(3, 'n')); } };
    await h.store.loadMore();
    // Page two answered n2 (an arrival) and a0 (already read): n2 is shown after a1, out of the server's order.
    assert.deepEqual(ids(), ['a0', 'a1', 'n2'], 'out of order: outside the guarantee');
    assert.equal(h.store.getState().load, 'ready');
    // The next successful read from page one corrects it.
    await h.store.loadFirst();
    assert.deepEqual(ids(), ['n0', 'n1']);
    // Fewer arrivals than a page during the read stay within it: one arrival before page two only duplicates n1, removed
    // by key, and the list stays in the server's order (m0, arrived after page one was read, comes with the next read).
    await h.store.loadMore();
    assert.deepEqual(ids(), ['n0', 'n1', 'n2', 'a0']);
    h.state.answer = (tool, args) => { if (tool === 'long_document_list' && args.offset === 2) { h.state.answer = null; documents.unshift(...archiveRows(1, 'm')); } };
    await h.store.loadMore();
    assert.deepEqual(ids(), ['n0', 'n1', 'n2', 'a0', 'a1', 'a2', 'a3']);
    assert.equal(h.store.getState().load, 'ready');
    h.end();
  }

  // ── loaded-subset filtering and sorting are disclosed, server conditions are not local ──
  {
    const { server, local } = splitConditions([
      { id: 'a', field: 'status', operator: 'is', values: ['failed'] }, { id: 'b', field: 'status', operator: 'isNot', values: ['running'] },
      { id: 'c', field: 'type', operator: 'is', values: ['md'] }, { id: 'd', field: 'origin', operator: 'is', values: [] },
    ]);
    assert.deepEqual(server, { status: 'failed', origin: '' }); assert.deepEqual(local.map(c => c.id), ['b', 'c', 'd']);
    const rows = normalizePage({ status: 'ok', count: 3, total_count: 9, limit: 100, offset: 0, documents: catalogue(3) }, { offset: 0 }).rows;
    assert.deepEqual(visibleRows(rows, { local: [{ field: 'type', operator: 'is', values: ['md'] }] }).map(r => r.id), ['d1']);
    assert.deepEqual(visibleRows(rows, { sort: { key: 'size', order: 'desc' } }).map(r => r.id), ['d2', 'd1', 'd0']);
    const note = coverage({ loaded: 3, total: 9, partial: false, filtered: false, localActive: true });
    assert.equal(note.text, '3 of 9 documents'); assert.match(note.note, /loaded documents only/); assert.equal(note.complete, false);
    assert.equal(coverage({ loaded: 3, total: 3, partial: false, filtered: false, localActive: true }).note, '', 'a complete catalogue needs no caveat');
    assert.deepEqual(visibleRows(rows, { sort: { key: 'name', order: 'asc' } }).map(r => r.id), ['d0', 'd1', 'd2']);
    assert.deepEqual(visibleRows(rows, { sort: { key: 'ingested', order: 'desc' } }).map(r => r.id), ['d0', 'd1', 'd2'], 'equal dates keep the server order');
  }

  // ── reader: exact identity, late answers, distinct failure classes ──
  {
    const a = deferred(), b = deferred();
    const h = harness({ gate: async (tool, args) => (tool !== 'long_document_get' ? undefined : args.document_id === 'd3' ? a.promise : args.document_id === 'd4' ? b.promise : undefined) });
    await h.controller.refresh();
    const rows = h.store.getState().rows;
    h.store.open(rows.find(r => r.id === 'd3'));      // held
    await tick();
    h.store.open(rows.find(r => r.id === 'd4'));      // latest wish
    await tick();
    a.resolve({ status: 'ok', space_id: 'billing-api', document: { ...catalogue(250)[3], content: 'SECRET of d3' }, content: 'SECRET of d3' });
    await tick(); await tick();
    assert.equal(h.store.getState().reader.id, 'd4'); assert.equal(h.store.getState().reader.status, 'loading', 'the late d3 answer is not shown as d4');
    b.resolve({ status: 'ok', space_id: 'billing-api', document: { ...catalogue(250)[4], content: 'body d4' }, content: 'body d4' });
    await tick(); await tick(); await tick();
    const reader = h.store.getState().reader;
    assert.equal(reader.id, 'd4'); assert.equal(reader.status, 'ok'); assert.equal(reader.result.content.text, 'body d4');
    assert.deepEqual(h.log.filter(([tool]) => tool === 'long_document_get').map(([, args]) => args),
      [{ document_id: 'd3', include_content: true, origin: 'document', space_id: 'billing-api' },
        { document_id: 'd4', include_content: true, origin: 'document', space_id: 'billing-api' }]);
    h.store.close();
    assert.equal(h.store.getState().reader, null);
    h.end();
  }
  {
    const doc = catalogue(2)[1];
    assert.equal(readerResult({ status: 'ok', document: { ...catalogue(2)[0], content: 'x' } }, 'd1').kind, 'mismatch');
    assert.equal(readerResult({ status: 'error', message: "Document 'd1' not found" }, 'd1').kind, 'not-found');
    assert.equal(readerResult({ status: 'not_found' }, 'd1').kind, 'not-found');
    assert.equal(readerResult({ status: 'error', message: "Access denied to space 'x'" }, 'd1').kind, 'denied');
    assert.equal(readerResult({ status: 'error', message: 'boom' }, 'd1').kind, 'error');
    assert.equal(readerResult(null, 'd1').kind, 'error');
    const binary = readerResult({ status: 'ok', document: { ...doc, content_format: 'raw' }, content_base64: 'AAAA', content_format: 'raw' }, 'd1');
    assert.equal(binary.content.kind, 'binary'); assert.equal(binary.content.text, '');
    const md = readerResult({ status: 'ok', document: { ...doc, content_type: 'md' }, content: '# t' }, 'd1');
    assert.equal(md.content.kind, 'markdown');
    const big = readerResult({ status: 'ok', document: { ...doc, filename: 'a.txt', content_type: 'txt' }, content: 'x'.repeat(250000) }, 'd1');
    assert.equal(big.content.truncated, true); assert.equal(big.content.text.length, 200000);
    assert.equal(readerResult({ status: 'ok', document: { ...doc, origin: 'mid_archive' } }, 'd1').row.origin.value, 'mid_archive');
    assert.equal(readerResult({ status: 'ok', document: { ...doc, origin: 'mid_archive' } }, 'd1',
      { origin: 'document', spaceId: 'billing-api' }).kind, 'mismatch');
  }

  // ── #1946: document-facing state names; the wire value and tone stay the server's ──
  {
    const names = Object.fromEntries(['succeeded', 'running', 'deprecated', 'failed', 'cleanup_pending'].map(v => [v, statusOf(v)]));
    assert.deepEqual(Object.values(names).map(s => s.label), ['Indexed', 'Indexing', 'Replaced', 'Failed', 'Cleanup pending']);
    assert.deepEqual(Object.values(names).map(s => s.value), Object.keys(names));
    assert.deepEqual(Object.values(names).map(s => s.tone), ['success', 'warning', 'neutral', 'danger', 'warning']);
    assert.deepEqual(statusOf('future_state'), { value: 'future_state', label: 'future_state', tone: 'neutral' });
  }

  // ── learned entities: explicit source link only; bounded views never prove absence ──
  {
    const view = (documentId, extra = {}) => ({ status: 'ok', graph_view: { status: 'ok', node_count: 3, edge_count: 2, total_node_count: 3, total_edge_count: 2, truncated: false,
      nodes: [{ id: 'n1', node_type: 'document', label: 'same-name.md', filename: 'same-name.md', ...(documentId ? { document_id: documentId } : {}) },
        { id: 'n2', node_type: 'entity', label: 'Alpha', type: 'System', mentions: 3 }, { id: 'n3', node_type: 'entity', label: 'Beta', type: 'Concept', mentions: 9 }],
      edges: [{ id: 'e1', from: 'n1', to: 'n2', type: 'MENTIONS' }, { id: 'e2', from: 'n3', to: 'n1', type: 'MENTIONS' }], ...extra } });
    // No link, or a link to another document: the file name is never a source link.
    for (const result of [view(null), view('other')]) {
      const found = learnedEntities(result, 'd1');
      assert.equal(found.kind, 'unlinked'); assert.equal(found.entities, undefined);
    }
    const linked = learnedEntities(view('d1'), 'd1');
    assert.equal(linked.kind, 'linked'); assert.deepEqual(linked.entities.map(e => e.label), ['Beta', 'Alpha']);
    // #2702: the file the entities belong to is named, so the header graph can find it by document_id.
    assert.equal(linked.documentId, 'd1');
    assert.equal(learnedEntities(view('other'), 'other').documentId, 'other');
    assert.equal(learnedEntities(view(null), 'd1').documentId, undefined);
    // #1946: the reader counts every linked entity beyond the listed ones; `total` stays the view's node total.
    assert.equal(linked.linked, 2); assert.equal(linked.total, 3);
    // #1946: equal mentions read in natural order (Entity 2 before Entity 10).
    const tied = view('d1'); tied.graph_view.nodes[1] = { ...tied.graph_view.nodes[1], label: 'Entity 10', mentions: 9 };
    tied.graph_view.nodes[2] = { ...tied.graph_view.nodes[2], label: 'Entity 2' };
    assert.deepEqual(learnedEntities(tied, 'd1').entities.map(e => e.label), ['Entity 2', 'Entity 10']);
    assert.equal(learnedEntities(view('d1', { truncated: true, total_node_count: 90 }), 'd1').bounded, true);
    assert.equal(learnedEntities({ status: 'ok' }, 'd1').kind, 'unavailable');
    assert.equal(learnedEntities({ status: 'ok', graph_view: { status: 'unavailable' } }, 'd1').kind, 'unavailable');
    assert.equal(learnedEntities({ status: 'error', message: "Access denied to space 'x'" }, 'd1').kind, 'denied');
  }

  // ── identity change resets the module: nothing crosses spaces or sessions ──
  {
    const h = harness();
    await h.controller.refresh();
    assert.equal(h.store.getState().rows.length, 100);
    const other = harness({ spaceId: 'other-space', documents: catalogue(3) });
    h.store.attach({ identity: { view: 'space-detail', spaceId: 'other-space', sessionGeneration: 1, epoch: 1 }, route: other.controller.snapshot().route, refresh() {}, act: other.controller.act });
    assert.equal(h.store.getState().rows.length, 0); assert.equal(h.store.getState().hasLoaded, false);
    h.end(); other.end();
  }

  // ── #1871: documentary and Memory Vault status beside their content (pure derivation, no read) ──
  {
    const seen = (graph, status = 'ready', extra = {}) => ({ sections: { overviewAlerts: { status, data: graph === undefined ? null : { graph } }, ...extra }, graphArchive: false });
    const healthy = { status: 'ok', connected: true, reachable: true, binding: 'embedded', bound: true,
      graph_stats: { document_count: 12, entity_count: 340, relation_count: 0, entity_types: { Person: 5, Org: 'x' } },
      config: { ontology: 'default' }, watermark: { bank_version: 7, commit_id: 'c1', flagged: true, recorded_at: '2026-10-01T00:00:00Z' },
      last_push: '2026-10-02T00:00:00Z', push_count: 3, files_pushed: 9 };
    const ready = documentsStatus(seen(healthy));
    assert.equal(ready.kind, 'ready');
    assert.deepEqual([ready.connection.label, ready.connection.tone, ready.binding], ['Connected and reachable', 'success', 'Embedded long runtime']);
    assert.deepEqual({ ...ready.counts }, { documents: 12, entities: 340, relations: 0 }, 'a reported zero stays zero');
    assert.deepEqual(ready.types.map(([name, value]) => [name, value]), [['Person', '5'], ['Org', 'Unavailable']], 'a malformed type count is unavailable, not 0');
    assert.equal(ready.ontology, 'default');
    assert.equal(ready.watermark.flagged, true);
    assert.deepEqual(ready.push.map(([label]) => label), ['Last push', 'Push count', 'Files pushed']);

    // Unknown, missing or contradictory facts are never presented as healthy or as zero.
    assert.equal(documentsStatus(seen({ status: 'ok' })).connection.label, 'Connection status unknown');
    assert.equal(documentsStatus(seen({ status: 'ok' })).counts, null);
    assert.equal(documentsStatus(seen({ status: 'ok', connected: true })).connection.label, 'Connected · reachability unknown');
    assert.equal(documentsStatus(seen({ status: 'ok', connected: true, reachable: true, graph_stats: {} })).counts.documents, null);
    assert.equal(countText(null), 'Unavailable'); assert.equal(countText(-1), 'Unavailable'); assert.equal(countText(0), '0');
    const failClosed = documentsStatus(seen({ status: 'ok', connected: true, reachable: true, binding: 'mystery' }));
    assert.deepEqual([failClosed.connection.tone, failClosed.connection.banner.title], ['danger', 'Unknown long binding — fail-closed']);
    assert.equal(documentsStatus(seen({ status: 'ok', connected: false })).connection.banner.title, 'Long runtime unavailable');
    const unbound = documentsStatus(seen({ status: 'ok', connected: false, embedded: true, bound: false }));
    assert.deepEqual([unbound.connection.label, unbound.binding, unbound.connection.banner.title], ['Unbound', 'Unbound', 'Waiting for the first ingestion']);
    const down = documentsStatus(seen({ status: 'ok', connected: true, reachable: false, binding: 'explicit', error: 'connect ECONNREFUSED',
      config: { url: 'https://user:secret@graph.example/api?token=abc', memory_id: 'mem-1' } }));
    assert.deepEqual([down.connection.label, down.connection.banner.title, down.connection.message], ['Unreachable', 'Explicit long runtime unreachable', 'connect ECONNREFUSED']);
    assert.deepEqual(down.explicit, [['URL', 'https://graph.example/api?token=%5Bredacted%5D'], ['Memory ID', 'mem-1']], 'credentials and query values never reach the page');
    assert.equal(down.counts, null, 'statistics of an unreachable runtime are not shown');
    assert.equal(redactEndpoint('not a url //u:p@h?x=1'), 'not a url //[redacted]@h?[redacted]');
    for (const raw of ['https://u:p@h/?a=1', 'graph.example?k=v']) assert.doesNotMatch(redactEndpoint(raw), /u:p@|a=1|k=v/);

    // Freshness and access are never invented.
    assert.equal(documentaryRead(seen(undefined, 'loading')).kind, 'loading');
    assert.equal(documentaryRead({ sections: {} }).kind, 'loading');
    assert.equal(documentaryRead(seen(undefined, 'error')).kind, 'error');
    assert.equal(documentaryRead(seen(undefined, 'ready')).kind, 'error', 'an answered status read without a graph is a failure');
    assert.equal(documentaryRead(seen(healthy, 'unauthorized')).kind, 'unauthorized');
    assert.equal(documentaryRead(seen(healthy, 'ready', { metadata: { status: 'unauthorized' } })).kind, 'unauthorized');
    const stale = documentsStatus(seen(healthy, 'stale'));
    assert.deepEqual([stale.kind, stale.stale], ['ready', true], 'the last answer is kept and flagged, not dropped or shown as current');
    assert.equal(documentsStatus(seen(healthy, 'partial')).partial, true);
    assert.equal(documentsStatus(seen({ ...healthy, status: 'error' })).kind, 'error');
    assert.equal(documentaryRead(seen({ ...healthy, archive: true })).kind, 'error', 'an archive-shaped answer is never the documentary status');
    assert.equal(documentaryRead(seen({ ...healthy, archive: true }, 'stale')).kind, 'error', 'nor is a held archive-shaped answer');
    // A composition without the Overview reads the documentary graph section, only while it is documentary.
    assert.equal(documentaryRead({ sections: { graph: { status: 'ready', data: healthy } }, graphArchive: false }).kind, 'ready');
    assert.equal(documentaryRead({ sections: { graph: { status: 'ready', data: healthy } }, graphArchive: true }).kind, 'loading');

    // Capture summary of the Vault: modes, backlog, and the reason indexing is stuck.
    const policy = { compaction_enabled: true, archive_enabled: false };
    const capture = captureStatus(seen({ ...healthy, mid_automation: policy, mid_archive_projection: { pending: 2, readable: true, oldest_at: '2026-09-29T00:00:00Z' } }));
    assert.deepEqual([capture.compaction, capture.transfer, capture.pending, capture.oldest], ['Enabled', 'Disabled by configuration', 2, '2026-09-29T00:00:00Z']);
    assert.notEqual(capture.issue, null, 'pending work remains visible before status is inspected');
    assert.equal(capture.issue.recovery, 'disabled', 'retained work stays visible when automatic processing is off');
    assert.equal(captureStatus(seen(healthy)), null, 'no automation policy, nothing shown');
    assert.equal(captureStatus(seen(undefined, 'loading')), null);
    const unknown = captureStatus(seen({ ...healthy, mid_automation: {}, mid_archive_projection: { pending: 0, readable: false } }));
    assert.deepEqual([unknown.compaction, unknown.transfer, unknown.pending], ['Unknown', 'Unknown', null], 'an unreadable backlog is unknown, never 0');
    assert.equal(unknown.issue.title, 'Capture backlog unavailable');
    assert.equal(captureStatus(seen({ ...healthy, mid_automation: policy, mid_archive_projection: { pending: 0, error: 'projection_unavailable' } })).pending, null);
    assert.equal(captureStatus(seen(healthy, 'stale')), null, 'no policy in the held answer');
    assert.equal(captureStatus(seen({ ...healthy, mid_automation: policy, mid_archive_projection: { pending: 1 } }, 'stale')).stale, true);
    const issue = indexingIssue({ error: 'invalid_output', blocked: 2, diagnostic: { phase: 'indexing', category: 'rate_limited', bank_path: 'a/b.md', job_id: 'job_1', observed_at: '2026-10-01T00:00:00Z',
      correlation_id: 'c-1', preimage_id: 'bad id' } }, policy, Date.parse('2026-10-01T00:00:00Z'));
    assert.equal(issue.message, 'We couldn’t finish preparing this saved memory for search. Your saved files are unchanged.');
    assert.equal(issue.details.find(([label]) => label === 'Cause')[1], 'The inference service is limiting requests.');
    assert.equal(issue.scope, 'Document indexing · a/b.md');
    assert.equal(issue.state, 'Automatic processing is off. Ask an administrator to check the settings.');
    assert.deepEqual(issue.details.map(([label]) => label), ['Code', 'Correlation', 'Cause', 'Step', 'Job', 'Failure observed'], 'an invalid capture id is dropped');
    assert.equal(issue.details[0][1], 'inference_rate_limited');
    const now = Date.parse('2026-10-01T00:00:00Z'), captureId = 'billing-api/2026-10-01T00-00-00-' + 'a'.repeat(32);
    const detail = { phase: 'embedding', category: 'timeout', preimage_id: captureId, job_id: 'old-failed' };
    const retained = { error: 'projection_unavailable', preimage_id: captureId, diagnostic: detail, blocked: 0, next_attempt_at: now / 1000 + 60 };
    const enabled = { archive_enabled: true };
    assert.equal(indexingIssue(retained, enabled, now).recovery, 'scheduled');
    assert.equal(indexingIssue(retained, enabled, now).nextAttempt, new Date(now + 60000).toISOString());
    assert.equal(indexingIssue({ ...retained, preimage_id: undefined, pending: 1 }, enabled, now).recovery, 'scheduled', 'one capture identifies the summary timestamp');
    assert.equal(indexingIssue({ ...retained, preimage_id: undefined, pending: 2, latest_job: { job_id: 'unrelated', status: 'running' } }, enabled, now).recovery, 'unknown', 'a global date and another job do not identify this capture');
    for (const state of ['running', 'queued']) {
      assert.equal(indexingIssue({ ...retained, files: [{ job_history: 'matched', state, job_status: state, job_id: 'current-retry' }] }, enabled, now).recovery, state);
      assert.equal(indexingIssue({ ...retained, next_attempt_at: 0, files: [{ job_history: 'not_in_window', state, job_status: state }] }, enabled, now).recovery, 'unknown', 'unverified history is not running proof');
    }
    assert.equal(indexingIssue({ ...retained, blocked: 1 }, enabled, now).recovery, 'blocked');
    assert.equal(indexingIssue({ ...retained, next_attempt_at: now / 1000 - 1 }, enabled, now).recovery, 'unknown', 'an elapsed date does not mean retrying');
    assert.equal(indexingIssue(retained, {}, now).recovery, 'unknown', 'no current automation policy means no promised automatic retry');
    assert.equal(indexingIssue({ ...retained, readable: false }, enabled, now).recovery, 'unknown');
    assert.equal(indexingIssue(retained, enabled, now).state, 'Hivemind will retry periodically. You don’t need to do anything.');
    assert.equal(indexingIssue({ ...retained, failures: 4 }, enabled, now).failedAttempts, 4);
    assert.equal(indexingIssue({ ...retained, preimage_id: undefined, pending: 2, failures: 99 }, enabled, now).failedAttempts, null, 'a summary maximum cannot be assigned to this capture');
    for (const eligibility of ['global_pause', 'not_allowlisted', 'space_disabled']) {
      const off = indexingIssue(retained, { archive_enabled: false, archive_eligibility: eligibility }, now);
      assert.match(off.state, eligibility === 'space_disabled' ? /space manager/ : /administrator/);
      assert.doesNotMatch(off.state, /retry periodically/);
    }
    const cleared = { ...retained, error: null, failures: 0, next_attempt_at: 0, pending_file_count: 2,
      files: [{ state: 'pending', job_history: 'not_recorded' }] };
    assert.notEqual(indexingIssue(cleared, enabled, now), null, 'an accepted manual retry stays visible');
    assert.equal(indexingIssue(cleared, enabled, now).recovery, 'waiting', 'an accepted manual retry is not verified indexing');
    assert.equal(indexingIssue(cleared, enabled, now).failedAttempts, 0, 'counter is since last reset, not lifetime failures');
    assert.equal(indexingIssue({ ...cleared, files: [{ state: 'running', job_status: 'running', job_history: 'matched' }] }, enabled, now).recovery, 'running');
    const partialAck = { ...cleared, diagnostic: null, pending_file_count: 1, files: [{ state: 'verification_pending', job_status: 'succeeded', job_history: 'matched' }] };
    assert.equal(indexingIssue(partialAck, enabled, now).recovery, 'verifying', 'partial ACK leaves remaining files visible without an error');
    assert.equal(indexingIssue(partialAck, {}, now).recovery, 'unknown', 'verification needs the current enabled policy');
    assert.equal(indexingIssue({ ...partialAck, files: partialAck.files.map(file => ({ ...file, job_history: 'not_in_window' })) }, enabled, now).recovery, 'waiting', 'unmatched history is not verification proof');
    assert.equal(indexingIssue({ ...cleared, pending_file_count: 0, files: [] }, enabled, now), null, 'no invented completed-indexing claim');
    assert.doesNotMatch(indexingIssue({ ...retained, next_attempt_at: 0 }, enabled, now).state, /Check this saved memory in Activity/);
    // Exercise the actual legacy function on the same independently asserted
    // contract. This is model parity, not a claim for a legacy browser route.
    const legacySource = fs.readFileSync(new URL('../../src/live_mem/static/js/admin/views-space-detail.js', import.meta.url), 'utf8');
    const legacyStart = legacySource.indexOf('    function archiveIndexingIssue(');
    const legacyEnd = legacySource.indexOf('    function archiveIndexingIssueHtml(', legacyStart);
    assert.ok(legacyStart >= 0 && legacyEnd > legacyStart);
    const legacyIssue = vm.runInNewContext('(' + legacySource.slice(legacyStart, legacyEnd).trim() + ')', {
      Date: class extends Date { static now() { return now; } },
      activityObject: value => value && typeof value === 'object' && !Array.isArray(value) ? value : null,
      ingestDate: value => typeof value === 'string' && Number.isFinite(Date.parse(value)) ? value : null,
      activityOpen: () => null,
    });
    for (const [input, config] of [[{ ...retained, failures: 4 }, enabled], [cleared, enabled], [partialAck, enabled],
      [{ ...retained, next_attempt_at: 0 }, enabled], ...['global_pause', 'not_allowlisted', 'space_disabled'].map(archive_eligibility => [retained, { archive_enabled: false, archive_eligibility }])]) {
      const actual = legacyIssue(input, config), expected = indexingIssue(input, config, now);
      for (const field of ['title', 'message', 'scope', 'state', 'capture', 'nextAttempt', 'failedAttempts']) assert.equal(actual[field], expected[field], `legacy ${field}`);
      assert.equal(JSON.stringify(actual.details.map(row => [row.label, row.value, !!row.timestamp])), JSON.stringify(expected.details));
    }


    for (const pending of [1, 3]) for (const next_attempt_at of [0, now / 1000 + 30]) {
      const summary = { readable: true, pending, error: null, diagnostic: null, failures: 0, next_attempt_at };
      const progress = indexingIssue(summary, enabled, now);
      assert.notEqual(progress, null, 'normal pending work stays visible');
      assert.equal(progress.recovery, 'waiting');
      assert.equal(progress.tone, 'information');
      assert.match(progress.message, new RegExp(`^${pending} saved memor${pending === 1 ? 'y is' : 'ies are'} waiting`));
      assert.doesNotMatch(progress.message + progress.state, /failure|again|another try|manager|retry periodically/i);
      assert.deepEqual(progress.details, []); assert.equal(progress.failedAttempts, null); assert.equal(progress.nextAttempt, null);
      const held = indexingIssue(summary, {}, now);
      assert.equal(held.recovery, 'unknown'); assert.match(held.state, /Automatic processing status is unknown/);
      assert.doesNotMatch(held.state, /manager|again|another try|need to do anything/);
      assert.equal(indexingIssue(summary, { archive_enabled: false, archive_eligibility: 'space_disabled' }, now).recovery, 'disabled');
      const mirror = legacyIssue(summary, enabled);
      for (const field of ['message', 'state', 'tone']) assert.equal(mirror[field], progress[field]);
      assert.equal(mirror.details.length, 0);
    }
    const firstIndex = indexingIssue({ preimage_id: captureId, pending_file_count: 1, error: null, diagnostic: null, failures: 0,
      files: [{ state: 'running', job_status: 'running', job_history: 'matched' }] }, enabled, now);
    assert.equal(firstIndex.recovery, 'running'); assert.doesNotMatch(firstIndex.state, /again/);
    assert.equal(firstIndex.failedAttempts, 0, 'the identified capture has its actual zero counter'); assert.deepEqual(firstIndex.details, []);
    assert.equal(indexingIssue({ error: 'x', diagnostic: { phase: 'indexing', bank_path: 'a\u0000b' } }).scope, 'Document indexing');
  }
}

// ── #2769 sequence explorer: the archive list's contract (points 1 to 11 on the ticket) as code, checked after every step of
//    generated sequences over the real store and controller. Every catalogue read is held until the sequence releases it,
//    with one of its possible answers; the catalogue changes between reads. Exhaustive up to a small length, then a
//    fixed-seed random walk. `HM_LONG_EXPLORER_REPORT=1` counts the violations instead of failing on the first one. ──
const PAGE_ONE = new Set(['first', 'retry', 'catalogue']);
const DELIBERATE = new Set(['first', 'retry', 'catalogue', 'more', 'explicit']);
// 'emptyShort' (round 7): an empty page that is not flagged partial but comes short of the total, an end not confirmed.
const OUTCOMES = ['ok', 'end', 'partial', 'partialEmpty', 'emptyShort', 'failed', 'refused'];

function seeded(seed) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}

async function archiveSequence(choose, report, bounded) {
  const spaceId = 'billing-api';
  let catalogue = Array.from({ length: 5 }, (_, i) => `a${i}`);
  let arrivals = 0;
  const archiveDoc = id => ({ document_id: id, filename: `${id}.md`, sha256: `h-${id}`, ingestion_status: 'succeeded', origin: 'mid_archive',
    source_path: `mid-archive/${spaceId}/${id}/bank/${id}.md`, size_bytes: 10, chunk_count: 1, ingested_at: '2026-10-10T00:00:00Z', captured_at: '2026-10-10T00:00:00Z' });
  const pending = [];
  let gets = 0;
  const server = async (tool, args) => {
    if (tool === 'long_document_list') return new Promise(resolve => { pending.push({ args: { ...args }, resolve, chain: null }); });
    if (tool === 'long_document_get') {
      gets += 1;
      return { status: 'ok', space_id: spaceId, document: { ...archiveDoc(args.document_id), content: 'body' }, content: 'body' };
    }
    if (tool === 'space_info') return { status: 'ok', space_id: spaceId, description: '', live: {}, bank: {} };
    return { status: 'ok' };
  };
  const store = createLongDocuments({ origin: 'mid_archive', pageLimit: 2 });
  const quiet = promise => { void Promise.resolve(promise).catch(() => {}); };
  let generation = 1, frame = null;
  const mountFrame = () => {
    const abort = new AbortController(), valid = { now: true };
    const mount = { container: { isConnected: true }, spaceId, view: 'space-detail', sessionGeneration: generation, epoch: 1, signal: abort.signal, isCurrent: () => valid.now };
    const controller = createSpaceController({
      mount, spaceId, route: { tab: 'memory', tier: 'long' }, identity: () => ({ permissions: ['read'] }), callTool: server,
      publish: next => { if (next.route.tab === 'memory') store.attach(next); }, breadcrumb: () => {}, readers: store.readers, actions: store.actions,
    });
    return { controller, end() { valid.now = false; abort.abort(); } };
  };
  frame = mountFrame();
  const flush = async () => { await new Promise(resolve => setImmediate(resolve)); await new Promise(resolve => setImmediate(resolve)); };
  await flush();

  // The explorer's own model of the lifecycle: whether Long shows the list, and the store's epoch (a leave or a rebind).
  let shown = false, epoch = 0, rebinds = 0, lastCurrent = null;
  const trace = [];
  let beyondPoint12 = false;
  const fail = (invariant, detail) => { const v = { invariant, detail, trace: [...trace], beyondPoint12 }; if (report) throw Object.assign(new Error('violation'), { violation: v }); assert.fail(`#2769 explorer, ${invariant}: ${detail}\n  sequence: ${trace.join(' → ')}`); };
  const ids = rows => rows.map(row => row.id);
  const retryVisible = s => shown && (((s.load === 'error' || s.load === 'waiting') && !(s.busy && !s.hasLoaded)) || (s.load === 'stale' && !s.busy));
  const moreEnabled = s => shown && ['ready', 'stale'].includes(s.load) && s.more && !s.busy;
  const current = () => pending.filter(p => p.chain && p.chain.epoch === epoch && !p.chain.superseded);

  const events = () => {
    const s = store.getState(), list = [];
    if (!shown) list.push('show'); else list.push('leave');
    if (retryVisible(s)) list.push('retry');
    if (shown && s.reader) list.push('catalogue');
    if (moreEnabled(s)) list.push('more');
    list.push('explicit', 'auto');
    if (rebinds < 1) list.push('rebind');
    if (shown && s.rows.length && s.reader?.id !== s.rows.at(-1).id) list.push('open');
    // Single arrivals, and edges on purpose (round 6): a burst of arrivals that brings the boundary to the last row of the
    // page before, at or after the last page of the next read's budget, then that read (Refresh button, or "Load more"
    // when offered), then every answer.
    // Point 12: the guarantee holds for reads during which fewer archives arrive than one page holds (two here). A read in
    // flight therefore sees at most one arrival, and a burst comes only between reads (unless the bound is lifted).
    const live = pending.filter(request => request.chain && request.chain.epoch === epoch && !request.chain.superseded);
    if (!bounded || live.every(request => (request.chain.arrivals ?? 0) + 1 < 2)) list.push('arrive');
    if ((!bounded || !pending.length) && shown && s.hasLoaded && catalogue.includes(s.rows.at(-1)?.id)) {
      for (const d of [-1, 0, 1]) list.push(`edge:explicit:${d}`);
      if (moreEnabled(s)) for (const d of [-1, 0, 1, 2]) list.push(`edge:more:${d}`);
    }
    const loaded = ids(s.rows).filter(id => catalogue.includes(id));
    if (loaded.length > 1) list.push('removeBefore');
    if (loaded.includes(s.rows.at(-1)?.id)) list.push('removeAt');
    if (catalogue.some(id => !ids(s.rows).includes(id))) list.push('removeAfter');
    pending.forEach((request, index) => OUTCOMES.forEach(outcome => list.push(`release:${index}:${outcome}`)));
    // "The network answers": every pending request is released as ok, in order, one checked step each, until none is left.
    if (pending.length) list.push('settle');
    return list;
  };
  const answer = (args, outcome) => {
    const slice = catalogue.slice(args.offset, args.offset + args.limit).map(archiveDoc);
    const base = { status: 'ok', space_id: spaceId, limit: args.limit, offset: args.offset, total_count: catalogue.length };
    if (outcome === 'failed') return { status: 'error', message: 'list down' };
    if (outcome === 'refused') return { status: 'error', code: 'access_denied', message: `Access denied to space '${spaceId}'` };
    if (outcome === 'partialEmpty') return { ...base, count: 0, documents: [], partial: true, warnings: ['archive partly unavailable'] };
    if (outcome === 'emptyShort') return { ...base, count: 0, documents: [] };
    if (outcome === 'partial') return { ...base, count: Math.min(1, slice.length), documents: slice.slice(0, 1), partial: true, warnings: ['archive partly unavailable'] };
    if (outcome === 'end') return { ...base, total_count: args.offset + slice.length, count: slice.length, documents: slice };
    return { ...base, count: slice.length, documents: slice };
  };

  let settling = false, chosen = 0;
  const forced = [];
  for (;;) {
    let event;
    if (forced.length) event = forced.shift();
    else if (settling && pending.length) event = 'release:0:ok';
    else {
      settling = false;
      const available = events();
      const pick = choose(available, chosen);
      if (pick === null) break;
      chosen += 1;
      event = available[pick];
    }
    trace.push(event);
    if (event === 'settle') { settling = true; continue; }
    if (event.startsWith('edge:')) {
      // Budget of the next read, in pages: those loaded + 5 (+ 1 for "Load more"). The boundary lands on the last row of
      // page budget + d ("Load more": budget − 1 + d, the last page that still leaves it its page past the boundary).
      const [, trigger, d] = event.split(':');
      const now = store.getState(), budget = Math.max(1, now.pages) + 5 + (trigger === 'more' ? 1 : 0);
      const page = (trigger === 'more' ? budget - 1 : budget) + Number(d);
      const count = page * 2 - 1 - catalogue.indexOf(now.rows.at(-1).id);
      if (count > 0) forced.push(`burst${count}`);
      forced.push(trigger, 'settle');
      continue;
    }
    const before = store.getState(), beforeEpoch = epoch, beforeGets = gets, known = new Set(pending);
    let released = null, response = null;
    if (event === 'show') { shown = true; quiet(store.loadFirst()); }
    else if (event === 'leave') { store.reset(); shown = false; epoch += 1; }
    else if (event === 'retry') quiet(store.loadFirst());
    else if (event === 'catalogue') quiet(store.refresh());
    else if (event === 'more') quiet(store.loadMore());
    else if (event === 'explicit') quiet(frame.controller.refresh());
    else if (event === 'auto') quiet(frame.controller.refresh({ automatic: true }));
    else if (event === 'rebind') {
      // A space or session change: the frame of the old identity ends, the new one attaches the store and the shelf mounts.
      rebinds += 1; frame.end(); generation += 1; epoch += 1; frame = mountFrame();
      if (shown) quiet(store.loadFirst());
    } else if (event === 'open') store.open(before.rows.at(-1));
    else if (event === 'arrive' || event.startsWith('burst')) {
      const count = event === 'arrive' ? 1 : Number(event.slice(5));
      for (let i = 0; i < count; i += 1) { arrivals += 1; catalogue = [`n${arrivals}`, ...catalogue]; }
      for (const request of pending) if (request.chain) {
        request.chain.changedDuring = true; request.chain.arrivals = (request.chain.arrivals ?? 0) + count;
        if (request.chain.arrivals >= 2 && request.chain.epoch === epoch && !request.chain.superseded) beyondPoint12 = true;
      }
    }
    else if (event.startsWith('remove')) {
      const loaded = ids(before.rows).filter(id => catalogue.includes(id));
      const gone = event === 'removeBefore' ? loaded[0] : event === 'removeAt' ? before.rows.at(-1).id : catalogue.find(id => !ids(before.rows).includes(id));
      catalogue = catalogue.filter(id => id !== gone);
      for (const request of pending) if (request.chain) { request.chain.removedDuring = true; request.chain.removals = (request.chain.removals ?? 0) + 1; }
    } else {
      const [, index, outcome] = event.split(':');
      released = pending.splice(Number(index), 1)[0];
      response = answer(released.args, outcome);
      released.outcome = outcome; released.response = response;
      // The page of a read that answered with its boundary.
      if (released.chain) {
        released.chain.answered = (released.chain.answered ?? 0) + 1;
        if (Array.isArray(response.documents)) (released.chain.answers ??= []).push(response.documents.map(d => d.document_id));
        if (released.chain.boundary && released.chain.boundaryAt === undefined && response.documents?.some(d => d.document_id === released.chain.boundary)) {
          released.chain.boundaryAt = released.chain.answered;
        }
      }
      // A confirmed end ends the catalogue there: the archives past it are gone.
      if (outcome === 'end' && catalogue.length > released.args.offset + response.count) {
        catalogue = catalogue.slice(0, released.args.offset + response.count);
        for (const request of pending) if (request.chain) { request.chain.removedDuring = true; request.chain.changedDuring = true; request.chain.removals = (request.chain.removals ?? 0) + 1; }
      }
      released.resolve(response);
    }
    await flush();
    const s = store.getState();
    const fresh = pending.filter(request => !known.has(request));

    // Each new catalogue request belongs to a read: a new one for a trigger, the same one for its next page.
    for (const request of fresh) {
      if (released && released.chain && !(PAGE_ONE.has(released.chain.origin) && released.chain.epoch !== epoch)) {
        if (released.chain.epoch !== epoch) fail('no read for a list left behind', `a read of epoch ${released.chain.epoch} reads on in epoch ${epoch}`);
        if (released.chain.superseded) fail('a superseded read stops', `the superseded ${released.chain.origin} read reads another page`);
        request.chain = released.chain;
      } else {
        const origin = released ? 'first' : event === 'show' || event === 'rebind' ? 'first' : event;
        const boundaryRead = !PAGE_ONE.has(origin) && before.hasLoaded;
        request.chain = { origin, epoch, superseded: false, removedDuring: false, pages: 0,
          boundary: boundaryRead ? before.rows.at(-1)?.id ?? null : null,
          budget: PAGE_ONE.has(origin) ? 1 : (boundaryRead ? Math.max(1, before.pages) : 1) + 5 + (origin === 'more' ? 1 : 0) };
        if (DELIBERATE.has(origin)) for (const other of pending) if (other.chain && other.chain !== request.chain && other.chain.epoch === epoch && other.chain.origin === 'auto') other.chain.superseded = true;
      }
      request.chain.pages += 1;
      if (!shown) fail('no request for a list not shown', `${request.chain.origin} reads offset ${request.args.offset} while Long is not shown`);
      if (request.chain.pages > request.chain.budget) fail('bounded read', `${request.chain.origin} reads ${request.chain.pages} pages, budget ${request.chain.budget}`);
    }

    // Points 1 to 11, after every step.
    if (!Array.isArray(s.rows)) fail('rows is an array', `rows is ${s.rows}`);
    if (new Set(ids(s.rows)).size !== s.rows.length) fail('rows are unique', ids(s.rows).join(','));
    if (s.load === 'stale' && s.more) fail('no "Load more" when frozen', 'stale with more');
    const live = current();
    if (live.length > 1) fail('one catalogue read in flight per epoch', live.map(p => p.chain.origin).join(' + '));
    const deliberate = live.some(p => DELIBERATE.has(p.chain.origin));
    if (shown && deliberate && !s.busy) fail('a deliberate read marks the shelf busy', `${live.map(p => p.chain.origin)} pending, busy false`);
    if (s.busy && !deliberate) fail('an automatic read never marks the shelf busy', `busy with ${live.map(p => p.chain.origin).join(',') || 'nothing'} pending`);
    if (shown && !pending.length && s.load === 'idle') fail('a list shown is read', 'shown, idle, nothing pending');
    if (before.reader && !['open', 'leave', 'rebind'].includes(event) && (s.reader?.id !== before.reader.id || gets !== beforeGets)) {
      fail('the open archive is kept', `reader ${before.reader.id} → ${s.reader?.id}, reads ${beforeGets} → ${gets}`);
    }
    if (epoch !== beforeEpoch) lastCurrent = null;
    if (s.load === 'stale' && lastCurrent && ids(s.rows).join() !== lastCurrent.join()) fail('oracle: a frozen list is the last current list', `${ids(s.rows)} for ${lastCurrent}`);
    const lost = epoch === beforeEpoch ? ids(before.rows).filter(id => !ids(s.rows).includes(id)) : [];
    const chain = released?.chain;
    const ended = released && !fresh.some(request => request.chain === chain);
    if (released && (!chain || chain.epoch !== epoch || chain.superseded)) {
      // An answer of a read left behind or superseded changes nothing (a re-read of the list shown again may start).
      if (lost.length || ids(s.rows).join() !== ids(before.rows).join() || s.load !== before.load) fail('a dropped answer changes nothing', `${chain?.origin} answer applied`);
    } else if (lost.length) {
      const reload = released && PAGE_ONE.has(chain.origin) && s.load === 'ready';
      const complete = released && s.load === 'ready' && lost.every(id => !catalogue.includes(id) || chain.removedDuring);
      if (!reload && !complete) fail('a shown list loses rows only by a complete read or a deliberate reload', `lost ${lost} on ${event} (${s.load})`);
    }
    if (released && chain && chain.epoch === epoch && !chain.superseded && ended) {
      const incomplete = ['partial', 'partialEmpty', 'failed', 'refused'].includes(released.outcome)
        || (released.outcome === 'emptyShort' && released.response.total_count > released.args.offset);
      if (!PAGE_ONE.has(chain.origin) && incomplete) {
        if (ids(s.rows).join() !== ids(before.rows).join()) fail('an incomplete read merges nothing', `${chain.origin} ${released.outcome} changed the rows`);
        // Frozen: a loaded list is kept as stale; with nothing loaded, a banner stays (the refusal's own, if refused).
        if (before.hasLoaded ? s.load !== 'stale' : !['error', 'waiting', 'denied'].includes(s.load)) fail('an incomplete read freezes what is shown', `${chain.origin} ${released.outcome}: ${before.load} → ${s.load}`);
      }
      // Complete only through the boundary (and, for "Load more", one page past it) or on a confirmed end (points 2 to 4).
      if (!PAGE_ONE.has(chain.origin) && s.load === 'ready' && chain.boundary) {
        const r = released.response;
        const end = !r.partial && r.offset + r.count >= r.total_count;
        const through = chain.boundaryAt !== undefined && (chain.origin !== 'more' || chain.answered > chain.boundaryAt);
        if (!end && !through) fail('complete only through the boundary or a confirmed end', `${chain.origin} ready after ${chain.answered} pages, boundary ${chain.boundary} answered on page ${chain.boundaryAt ?? 'none'}`);
      }
      // Oracle (round 6): the fake catalogue knows the true list. A committed list is exactly the pages its read was
      // answered, deduplicated (the residual: an arrival during the read duplicates a row, a removal skips one); when the
      // catalogue did not change during the read, it is a contiguous prefix of the true list.
      if (s.load === 'ready' && (chain.answers?.length ?? 0) > 0) {
        const read = [...new Set(chain.answers.flat())];
        if (ids(s.rows).join() !== read.join()) fail('oracle: a current list is its read', `${chain.origin} shows ${ids(s.rows)} for pages ${chain.answers.map(page => page.join('+')).join(' | ')}`);
        if (!chain.changedDuring && !chain.removedDuring && ids(s.rows).join() !== catalogue.slice(0, s.rows.length).join()) {
          fail('oracle: a current list is a prefix of the true list', `${chain.origin} shows ${ids(s.rows)}, catalogue ${catalogue.slice(0, s.rows.length + 2)}`);
        }
        if (!PAGE_ONE.has(chain.origin) && epoch === beforeEpoch) {
          const missing = ids(before.rows).filter(id => catalogue.includes(id) && !ids(s.rows).includes(id));
          if (missing.length > (chain.removals ?? 0)) fail('oracle: a refresh keeps every shown row that still exists', `${chain.origin} dropped ${missing}`);
        }
        if (chain.origin === 'more') {
          const r = released.response, at = ids(s.rows).indexOf(chain.boundary);
          const end = !r.partial && r.offset + r.count >= r.total_count;
          // The accepted residual (correction on #2769): an arrival during the read duplicates a row of the page past the
          // boundary, removed by key, and a removal skips one; each costs one row of that page for this read only.
          if (!end && (at < 0 || s.rows.length - 1 - at < 2 - (chain.removals ?? 0) - (chain.arrivals ?? 0))) fail('oracle: "Load more" reads a page past its boundary', `${ids(s.rows)} past ${chain.boundary}`);
        }
      } else if (!PAGE_ONE.has(chain.origin) && before.hasLoaded && epoch === beforeEpoch) {
        // A boundary read that did not complete leaves the list frozen, with its rows untouched.
        if (ids(s.rows).join() !== ids(before.rows).join() || s.load !== 'stale') fail('oracle: an incomplete read freezes the list untouched', `${chain.origin} ${released.outcome}: ${before.load} → ${s.load}, ${ids(before.rows)} → ${ids(s.rows)}`);
      }
      if (DELIBERATE.has(chain.origin)) {
        if (s.load === 'idle') fail("a deliberate read's result is applied", `${chain.origin} ${released.outcome} left the list idle`);
        if (PAGE_ONE.has(chain.origin) && released.outcome === 'ok' && ids(s.rows).join() !== released.response.documents.map(d => d.document_id).join()) {
          fail("a deliberate read's result is applied", `${chain.origin} shows ${ids(s.rows)} for ${released.response.documents.map(d => d.document_id)}`);
        }
      }
    }
    if (s.load === 'ready') lastCurrent = ids(s.rows);
  }
  // Every held request is answered at the end, so nothing is left pending between sequences.
  for (const request of pending.splice(0)) request.resolve({ status: 'error', message: 'end of sequence' });
  frame.end();
  await flush();
  return trace.length;
}

export async function exploreArchiveSequences({ exhaustive = 4, walks = 20000, minLength = 10, maxLength = 15, seed = 2769,
  report = process.env.HM_LONG_EXPLORER_REPORT === '1', bounded = process.env.HM_LONG_EXPLORER_UNBOUNDED !== '1' } = {}) {
  const found = new Map();
  let sequences = 0, steps = 0;
  const run = async choose => {
    sequences += 1;
    try { steps += await archiveSequence(choose, report, bounded); }
    catch (error) {
      if (!error.violation) throw error;
      const entry = found.get(error.violation.invariant) ?? { count: 0, beyondPoint12: 0, example: error.violation.trace.join(' → '), detail: error.violation.detail };
      entry.count += 1; if (error.violation.beyondPoint12) entry.beyondPoint12 += 1; found.set(error.violation.invariant, entry);
    }
  };
  // Exhaustive: every sequence of `exhaustive` steps, enumerated as an odometer over the choices available at each step.
  const odometer = [];
  for (;;) {
    const widths = [];
    await run((available, step) => {
      if (step >= exhaustive) return null;
      widths[step] = available.length;
      return odometer[step] ?? 0;
    });
    let at = widths.length - 1;
    while (at >= 0 && (odometer[at] ?? 0) + 1 >= widths[at]) at -= 1;
    if (at < 0) break;
    odometer[at] = (odometer[at] ?? 0) + 1;
    odometer.length = at + 1;
  }
  const exhaustiveSequences = sequences;
  // Random walk: a fixed seed, so a failure is reproduced by the same run.
  const random = seeded(seed);
  for (let walk = 0; walk < walks; walk += 1) {
    const length = minLength + Math.floor(random() * (maxLength - minLength + 1));
    await run((available, step) => (step >= length ? null : Math.floor(random() * available.length)));
  }
  const violations = [...found.values()].reduce((sum, entry) => sum + entry.count, 0);
  return { exhaustive, exhaustiveSequences, walks, seed, minLength, maxLength, bounded, sequences, steps, violations, found: Object.fromEntries(found) };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  // `HM_LONG_EXPLORER_ONLY=1` runs the explorer alone (to count what it finds on an older head).
  if (process.env.HM_LONG_EXPLORER_ONLY !== '1') await verifySpaceLong();
  const limits = process.env.HM_LONG_EXPLORER_WALKS ? { walks: Number(process.env.HM_LONG_EXPLORER_WALKS) } : {};
  const explored = await exploreArchiveSequences(limits);
  console.log(`#2769 archive sequences: ${explored.exhaustiveSequences} exhaustive (length ${explored.exhaustive}) + ${explored.walks} random walks `
    + `(seed ${explored.seed}, length ${explored.minLength}–${explored.maxLength}${explored.bounded ? '' : ', arrivals during a read unbounded'}), `
    + `${explored.steps} steps, ${explored.violations} violations`);
  if (explored.violations) { console.log(JSON.stringify(explored.found, null, 2)); process.exitCode = 1; }
  else console.log('Space LONG documents lifecycle: ok');
}
