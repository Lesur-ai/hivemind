// #1510 gap: new composition reads/actions; existing host/transport tests own
// real session/route disposal. This witness controls hostile async ordering.
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { LOCAL_CALLER, localProfileHint } from './local_profile_hint.mjs';
import { createSpaceController } from '../../frontend/portal/src/shell/space-base/controller.js';
import { knownCount, legacySpaceRoute, spaceRoute } from '../../frontend/portal/src/shell/space-base/contracts.js';
import { DOCUMENTS_READER, VAULT_READER, documentCount, graphAuto, graphSource } from '../../frontend/portal/src/shell/space-base/graph/model.js';
import { documentaryActions, documentaryCount, documentaryExists, documentaryGraph, longBinding, vaultCount } from '../../frontend/portal/src/shell/space-base/documentary.js';
import { readActivityMonitor, selectActivityMonitor } from '../../frontend/portal/src/shell/space-base/activity-data.js';
import { readAlertSources } from '../../frontend/portal/src/shell/space-base/overview-data.js';
import { publicSettingsSection, publicSpaceComposition, publicSpaceHash, publicSpaceParams, publicSpaceRoute } from '../../frontend/portal/src/shell/space-base/public-route.js';
import { CONSOLIDATION_SCOPES, SHORT_CAP, SHORT_PAGE, TIER_SEGMENTS, cleanNote, consolidateControl, consolidationAction, consolidationRights, coverage,
  createShortReader, createShortStore, departedNotes, nextLimit, notePreview, noteValues, readCovers, sortNotes } from '../../frontend/portal/src/shell/space-base/short.js';

const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
function harness(overrides = {}, onPublish = null) {
  const abort = new AbortController();
  let valid = true, frame, crumbs;
  const calls = [], signals = [];
  const mount = { container: { isConnected: true }, spaceId: 'billing-api', view: 'space-detail',
    sessionGeneration: 5, epoch: 8, signal: abort.signal, isCurrent: () => valid };
  const controller = createSpaceController({ mount, spaceId: mount.spaceId, identity: () => ({ permissions: ['read'] }),
    callTool: async (tool, args, options) => { calls.push([tool, args]); signals.push(options.signal); return { status: 'ok', space_id: args.space_id }; },
    publish: next => { frame = next; onPublish?.(next); }, breadcrumb: next => { crumbs = next; }, ...overrides });
  return { controller, mount, calls, signals, get frame() { return frame; }, get crumbs() { return crumbs; },
    invalidate() { valid = false; }, end() { valid = false; abort.abort(); } };
}

export async function verifySpaceBase() {
// #1693: no selector. The header graph's memory is fixed by the route (Documents: documents, LONG: the
// Memory Vault) and, elsewhere, decided by the documentary status the Overview already reads. A change of
// memory withdraws the old drawing at once and fences its late reply; deciding costs no extra request.
{
  const alerts = { gate: null, reads: 0, count: 0, fail: false };
  const calls = { documentary: 0, archive: 0 };
  const published = [];
  const held = { archive: null, documentary: null };
  const reader = { tab: 'frame', source: graphSource, auto: graphAuto,
    read: ctx => ctx.call('graph_status', { include_graph: true, ...(ctx.graphArchive ? { archive: true } : {}) }) };
  const h = harness({ readers: { graph: reader,
      overviewAlerts: { tab: '*', read: async () => {
        alerts.reads++;
        if (alerts.gate) await alerts.gate.promise;
        return alerts.fail ? { status: 'error' } : { status: 'ok', graph: { connected: true, reachable: true, graph_stats: { document_count: alerts.count } } };
      } } },
    callTool: async (tool, args) => {
      if (tool !== 'graph_status') return { status: 'ok', space_id: args.space_id };
      if (args.archive) { calls.archive++; if (held.archive) return held.archive.promise; return { status: 'ok', archive: true, graph_stats: { document_count: 8 } }; }
      calls.documentary++;
      if (held.documentary) return held.documentary.promise;
      return { status: 'ok', graph_stats: { document_count: 3 } };
    } }, next => published.push(next));
  const graphReads = () => calls.documentary + calls.archive;

  // A route that fixes the graph needs no other read to decide.
  const first = h.controller.refresh();
  await first;
  assert.equal(h.frame.graphArchive, true, 'no documents: the long-memory graph is the default');
  assert.equal(graphReads(), 1); assert.equal(calls.archive, 1);
  assert.equal(h.frame.sections.graph.data.archive, true);
  assert.equal('selectGraphArchive' in h.frame, false, 'the source selector API is gone');

  await h.controller.select('documents');
  assert.equal(h.frame.graphArchive, false, 'Documents shows the documentary graph');
  assert.equal(h.frame.sections.graph.data?.graph_stats?.document_count, 3);
  assert.equal(calls.documentary, 1);

  // Withdrawn at once and fenced: LONG held, Documents selected again, the late Vault reply is dropped.
  held.archive = deferred();
  const toLong = h.controller.select('memory', 'long');
  assert.equal(h.frame.graphArchive, true);
  assert.equal(h.frame.sections.graph.data, null, 'the documentary drawing never stays under the Vault title');
  const back = h.controller.select('documents');
  assert.equal(h.frame.graphArchive, false);
  held.archive.resolve({ status: 'ok', archive: true, graph_stats: { document_count: 999 } });
  await toLong.catch(() => {}); await back;
  // Not even a transient publication pairs a route with the other memory's graph.
  const mismatched = published.filter(next => (next.route.tab === 'memory' && next.route.tier === 'long' && next.graphArchive === false)
    || (next.route.tab === 'documents' && next.graphArchive === true));
  assert.deepEqual(mismatched, [], 'no published frame shows the Vault route over the documentary graph, or Documents over the Vault');
  assert.equal(h.frame.sections.graph.data.graph_stats.document_count, 3, 'a late Vault answer never repaints Documents');
  held.archive = null;

  // Undecided tab: the graph waits for the documentary status of the very same refresh, then reads once.
  await h.controller.select('memory', 'long');
  assert.equal(h.frame.graphArchive, true);
  alerts.count = 5; alerts.gate = deferred();
  const before = graphReads();
  const toOverview = h.controller.select('overview');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(graphReads(), before, 'no graph request is made before the choice is known');
  alerts.gate.resolve(); alerts.gate = null;
  await toOverview;
  assert.equal(h.frame.graphArchive, false, 'documents exist: the documentary graph');
  assert.equal(graphReads(), before + 1, 'exactly one graph read; neither memory is probed to decide');

  // The same refresh with no document: Vault again, still one read.
  alerts.count = 0;
  const again = graphReads();
  await h.controller.refresh();
  assert.equal(h.frame.graphArchive, true);
  assert.equal(graphReads(), again + 1);

  // The documentary read failing is not proof of documents: the default stays.
  alerts.fail = true;
  await h.controller.refresh().catch(() => {});
  assert.equal(h.frame.graphArchive, true);
  alerts.fail = false;

  // Switching tabs inside the same family never re-reads data it already holds; automatic cycles never read it.
  const settled = graphReads();
  await h.controller.select('activity');
  await h.controller.refresh({ automatic: true });
  assert.equal(graphReads(), settled, 'tab switches and automatic cycles keep the header graph');
  h.end();
}
// Round 1 (F1) and round 2 (fix-regression): the header graph is chosen from the documentary status as soon as that read
// answers, and everything that presents the same observation (binding wording, header count, rights) sees it as early
// as the graph does. Slow, unrelated reads of the same Overview pass (pending captures, failed jobs) hold neither.
const absentVault = { status: 'ok', archive: true, connected: false, reachable: false, reason: 'archive_not_configured' };
for (const { name, documentary, vault, archive, binding, count } of [
  { name: 'documents', documentary: { status: 'ok', connected: true, reachable: true, graph_stats: { document_count: 3 }, portal_actions: { long_reindex: true } },
    vault: { status: 'ok', archive: true, graph_stats: { document_count: 8 } }, archive: false, binding: 'bound', count: 3 },
  { name: 'no documents', documentary: { status: 'ok', connected: true, reachable: true, graph_stats: { document_count: 0 } },
    vault: { status: 'ok', archive: true, graph_stats: { document_count: 8 } }, archive: true, binding: 'bound', count: 0 },
  { name: 'LONG not bound', documentary: { status: 'ok', connected: false, embedded: true, bound: false }, vault: absentVault, archive: true, binding: 'unbound', count: null },
  { name: 'LONG not connected', documentary: { status: 'ok', connected: false }, vault: absentVault, archive: true, binding: 'unconfigured', count: null },
]) {
  const held = { pending: deferred(), failed: deferred() };
  const calls = [];
  const h = harness({ readers: {
      graph: { tab: 'frame', source: graphSource, auto: graphAuto,
        read: ctx => ctx.call('graph_status', { include_graph: true, ...(ctx.graphArchive ? { archive: true } : {}) }) },
      overviewAlerts: { tab: '*', read: ctx => readAlertSources(ctx, null, null) } },
    callTool: async (tool, args) => {
      calls.push([tool, args]);
      if (tool === 'long_pending_list') return held.pending.promise;
      if (tool === 'long_ingest_list') return held.failed.promise;
      if (tool === 'graph_status') return args.archive ? vault : documentary;
      return { status: 'ok', space_id: args.space_id };
    } });
  const refreshing = h.controller.refresh();
  for (let tick = 0; tick < 12; tick += 1) await new Promise(resolve => setImmediate(resolve));
  const graphReads = calls.filter(([tool, args]) => tool === 'graph_status' && args.include_graph === true);
  assert.equal(graphReads.length, 1, `${name}: the graph is read while the unrelated alert reads are still held`);
  assert.equal(graphReads[0][1].archive === true, archive, `${name}: the memory is chosen from the documentary status alone`);
  assert.equal(h.frame.sections.overviewAlerts.status, 'loading', `${name}: the unrelated reads really are still in flight`);
  assert.equal(h.frame.sections.graph.status, 'ready');
  assert.equal(h.frame.graphArchive, archive);
  // Everything presenting the same observation is as early as the graph (the wording must not wait either).
  assert.equal(longBinding(h.frame), binding, `${name}: binding wording while the alerts are held`);
  assert.equal(documentaryCount(h.frame), count, `${name}: header count while the alerts are held`);
  assert.equal(documentaryActions(h.frame)?.long_reindex === true, name === 'documents', `${name}: rights while the alerts are held`);
  held.pending.resolve({ status: 'error' });
  for (let tick = 0; tick < 6; tick += 1) await new Promise(resolve => setImmediate(resolve));
  held.failed.resolve({ status: 'error' });
  await refreshing.catch(() => {});
  assert.equal(calls.filter(([tool, args]) => tool === 'graph_status' && args.include_graph === true).length, 1, `${name}: still exactly one graph read`);
  assert.equal(longBinding(h.frame), binding, `${name}: the finished read says the same`);
  h.end();
}
// A stale pass can neither publish nor overwrite an observation (same fence as any read).
{
  const gate = deferred(); let first = true;
  const h = harness({ readers: { overviewAlerts: { tab: '*', read: ctx => readAlertSources(ctx, null, null) } },
    callTool: async (tool, args) => {
      if (tool === 'graph_status') {
        if (first) { first = false; return gate.promise; }
        return { status: 'ok', connected: true, reachable: true, graph_stats: { document_count: 5 } };
      }
      if (tool === 'long_pending_list') return { status: 'error' };
      return { status: 'ok', space_id: args.space_id };
    } });
  const stale = h.controller.refresh();
  for (let tick = 0; tick < 6; tick += 1) await new Promise(resolve => setImmediate(resolve));
  await h.controller.select('memory', 'short');
  for (let tick = 0; tick < 12; tick += 1) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.frame.observed.documentary?.graph_stats?.document_count, 5, 'the current pass published its answer');
  gate.resolve({ status: 'ok', connected: false });
  for (let tick = 0; tick < 12; tick += 1) await new Promise(resolve => setImmediate(resolve));
  await stale.catch(() => {});
  assert.equal(h.frame.observed.documentary?.graph_stats?.document_count, 5, 'a stale pass never overwrites the observation');
  h.end();
}
// A composition without the Overview keeps the documentary graph it always read.
{
  const seen = [];
  const h = harness({ readers: { graph: { tab: 'frame', source: graphSource, auto: graphAuto,
      read: ctx => ctx.call('graph_status', { ...(ctx.graphArchive ? { archive: true } : {}) }) } },
    callTool: async (tool, args) => { seen.push(args); return { status: 'ok', space_id: args.space_id }; } });
  await h.controller.refresh();
  assert.equal(h.frame.graphArchive, false); assert.equal(seen.filter(args => args.archive).length, 0);
  h.end();
}
// The header's two graphs join the refresh's shared reads: the policy read of the same memory costs no third call.
{
  const seen = [];
  const graph = (archive, include_graph = true) => ctx => ctx.call('graph_status', { include_graph, ...(archive(ctx) ? { archive: true } : {}) });
  const h = harness({ readers: {
    graph: { tab: 'frame', source: graphSource, auto: graphAuto, read: graph(ctx => ctx.graphArchive) },
    // A tab reader that asks the documentary status only, as the Overview's LONG condition read does: it stays its own read.
    longCondition: { tab: '*', read: async ctx => ({ status: 'ok', graph: await ctx.call('graph_status', { include_graph: false }) }) },
    [VAULT_READER]: { tab: 'frame', read: graph(() => true) }, [DOCUMENTS_READER]: { tab: 'frame', read: graph(() => false) } },
    callTool: async (tool, args) => {
      if (tool === 'graph_status') seen.push(args);
      return { status: 'ok', space_id: args.space_id, ...(args.include_graph ? { graph_view: { nodes: [], edges: [] } } : {}) };
    } });
  await h.controller.refresh();
  assert.equal(h.frame.graphArchive, false);
  // Every graph_status request of the refresh, none filtered out: one graph read per memory (the policy read shared)
  // and the separate status-only documentary read.
  const requests = () => seen.map(args => `${args.archive === true ? 'vault' : 'documents'}:${args.include_graph === true ? 'graph' : 'status'}`).sort();
  assert.deepEqual(requests(), ['documents:graph', 'documents:status', 'vault:graph']);
  seen.length = 0;
  await h.controller.refresh();
  assert.deepEqual(requests(), ['documents:graph', 'documents:status', 'vault:graph'], 'every explicit refresh shares again');
  h.end();
}
// #2717: a tab switch never reads again a graph the header already holds with identical arguments. An explicit refresh,
// a change of arguments and a new mount (a page load) still read.
{
  const seen = [];
  const graph = (archive, extra = {}) => ctx => ctx.call('graph_status', { include_graph: true, ...extra, ...(archive(ctx) ? { archive: true } : {}) });
  const make = (policyExtra = {}) => harness({ route: { tab: 'memory', tier: 'long' }, readers: {
    // The same declarations as graph/module.jsx: the three header graph reads are `held`.
    graph: { tab: 'frame', held: true, source: graphSource, auto: graphAuto, read: graph(ctx => ctx.graphArchive, policyExtra) },
    [VAULT_READER]: { tab: 'frame', held: true, read: graph(() => true) }, [DOCUMENTS_READER]: { tab: 'frame', held: true, read: graph(() => false) } },
    callTool: async (tool, args) => {
      if (tool === 'graph_status') seen.push(args);
      return { status: 'ok', space_id: args.space_id, ...(args.include_graph ? { archive: args.archive === true, graph_view: { nodes: [], edges: [] } } : {}) };
    } });
  const graphRequests = () => seen.map(args => `${args.archive === true ? 'vault' : 'documents'}${args.view ? `:${args.view}` : ''}`).sort();
  const h = make();
  await h.controller.refresh();
  assert.equal(h.frame.graphArchive, true, 'the Long route reads the Memory Vault');
  assert.deepEqual(graphRequests(), ['documents', 'vault'], 'entry: one read per graph, the policy read shared');
  seen.length = 0;
  await h.controller.select('documents');
  assert.equal(h.frame.graphArchive, false);
  assert.deepEqual(graphRequests(), [], 'Long to Documents: the Documents graph the header holds is not read again');
  assert.equal(h.frame.sections.graph.status, 'ready', 'the routed graph is shown from what the header holds');
  assert.deepEqual(h.frame.sections.graph.data, h.frame.sections[DOCUMENTS_READER].data);
  await h.controller.select('memory', 'long');
  assert.equal(h.frame.graphArchive, true);
  assert.deepEqual(graphRequests(), [], 'Documents to Long: the Memory Vault the header holds is not read again');
  assert.deepEqual(h.frame.sections.graph.data, h.frame.sections[VAULT_READER].data);
  await h.controller.refresh();
  assert.deepEqual(graphRequests(), ['documents', 'vault'], 'an explicit refresh still reads each graph once');
  h.end();
  // A policy read whose arguments differ from what the header holds is a different read: it is made.
  seen.length = 0;
  const other = make({ view: 'bounded' });
  await other.controller.refresh();
  seen.length = 0;
  await other.controller.select('documents');
  assert.deepEqual(graphRequests(), ['documents:bounded'], 'a change of arguments reads');
  other.end();
  // A read that failed drops what was held: the next tab switch reads again instead of passing a stale answer off as current.
  seen.length = 0;
  let failing = false;
  const flaky = harness({ route: { tab: 'memory', tier: 'long' }, readers: {
    graph: { tab: 'frame', held: true, source: graphSource, auto: graphAuto, read: graph(ctx => ctx.graphArchive) },
    [VAULT_READER]: { tab: 'frame', held: true, read: graph(() => true) }, [DOCUMENTS_READER]: { tab: 'frame', held: true, read: graph(() => false) } },
    callTool: async (tool, args) => {
      if (tool === 'graph_status') seen.push(args);
      if (failing && tool === 'graph_status' && args.archive !== true) return { status: 'error' };
      return { status: 'ok', space_id: args.space_id, ...(args.include_graph ? { archive: args.archive === true, graph_view: { nodes: [], edges: [] } } : {}) };
    } });
  await flaky.controller.refresh();
  failing = true;
  await flaky.controller.refresh().catch(() => {});
  failing = false; seen.length = 0;
  // The header's own documents section stays unconfirmed (its refresh failed), so the pass reports it: only the reads matter here.
  await flaky.controller.select('documents').catch(() => {});
  assert.deepEqual(graphRequests(), ['documents'], 'a failed documents read is not held: the tab switch reads it again');
  flaky.end();
}
assert.throws(() => harness({ readers: { graph: { tab: 'frame', source: () => null, read: async () => ({ status: 'ok' }) } } }), /reader/, 'a policy needs both halves');
assert.throws(() => harness({ readers: { graph: { tab: 'settings', held: true, read: async () => ({ status: 'ok' }) } } }), /reader/, 'only a frame reader can hold its answer');
assert.throws(() => harness({ readers: { graph: { tab: 'frame', held: false, read: async () => ({ status: 'ok' }) } } }), /reader/, 'held is true or absent');
assert.throws(() => harness({ readers: { graph: { tab: 'settings', source: () => null, auto: () => null, read: async () => ({ status: 'ok' }) } } }), /reader/, 'only a frame reader has a policy');
// The documentary observation is never an archive-shaped answer, and a header graph of the Memory Vault is no document count.
{
  const alerts = status => ({ status, data: { graph: { connected: true, reachable: true, archive: true, graph_stats: { document_count: 9 }, portal_actions: { long_reindex: true } } } });
  const snapshot = (sections, graphArchive = false) => ({ sections, graphArchive });
  assert.equal(documentaryGraph(snapshot({ overviewAlerts: alerts('ready') })), null, 'an archive-shaped Overview read is not documentary');
  assert.equal(documentaryCount(snapshot({ overviewAlerts: alerts('ready') })), null);
  assert.equal(documentaryActions(snapshot({ overviewAlerts: alerts('ready') })), null, 'Memory Vault answers never carry documentary rights');
  const own = { status: 'ready', data: { graph: { connected: true, reachable: true, graph_stats: { document_count: 4 }, portal_actions: { long_reindex: true } } } };
  assert.equal(documentaryCount(snapshot({ overviewAlerts: own })), 4);
  assert.deepEqual(documentaryActions(snapshot({ overviewAlerts: own })), { long_reindex: true });
  assert.equal(documentaryExists(documentaryGraph(snapshot({ overviewAlerts: own }))), true);
  assert.equal(documentaryExists({ connected: true, reachable: true, graph_stats: { document_count: 0 } }), false, 'zero is not a document');
  assert.equal(documentaryExists({ connected: true, reachable: false, graph_stats: { document_count: 3 } }), false, 'an unreachable LONG proves nothing');
  assert.equal(documentaryExists({ connected: true, graph_stats: {} }), false);
  // Without the Overview, only a documentary graph section counts; a Vault section is never a document count.
  assert.equal(documentCount({ sections: { graph: { status: 'ready', data: { archive: true, graph_stats: { document_count: 8 } } } } }), null);
  assert.equal(documentCount({ sections: { graph: { status: 'ready', data: { graph_stats: { document_count: 8 } } } } }), 8);
  assert.equal(documentaryCount(snapshot({ graph: { status: 'ready', data: { connected: true, reachable: true, graph_stats: { document_count: 8 } } } })), 8);
  assert.equal(documentaryCount(snapshot({ graph: { status: 'ready', data: { connected: true, reachable: true, graph_stats: { document_count: 8 } } } }, true)), null);
  // The header's Memory Vault count comes only from the header's Vault graph read: a Vault never created holds 0
  // captures, an unreachable or non-archive answer stays unknown, and the documentary count never leaks into it.
  const vault = data => snapshot({ [VAULT_READER]: { status: 'ready', data } });
  // The header counts the Vault's entities, never its archives (Product Designer, 2026-11-17).
  assert.equal(vaultCount(vault({ archive: true, connected: true, reachable: true, graph_stats: { document_count: 8, entity_count: 116 } })), 116);
  assert.equal(vaultCount(vault({ archive: true, connected: true, reachable: true, graph_stats: { document_count: 8 } })), null, 'an archive count is no entity count');
  assert.equal(vaultCount(vault({ archive: true, connected: false, reachable: false, reason: 'archive_not_configured' })), 0);
  assert.equal(vaultCount(vault({ archive: true, connected: false, reason: 'archive_unavailable' })), null);
  assert.equal(vaultCount(vault({ archive: true, connected: true, reachable: false, graph_stats: { document_count: 8 } })), null);
  assert.equal(vaultCount(vault({ connected: true, reachable: true, graph_stats: { document_count: 8 } })), null, 'a documentary answer is no Vault count');
  assert.equal(vaultCount(vault(null)), null);
  // A failed refresh keeps the previous answer as unconfirmed data, never as the current count, until a read answers.
  const answered = { archive: true, connected: true, reachable: true, graph_stats: { entity_count: 116 } };
  const vaultSection = section => snapshot({ [VAULT_READER]: section });
  assert.equal(vaultCount(vaultSection({ status: 'stale', data: answered })), null, 'a failed refresh shows no count');
  assert.equal(vaultCount(vaultSection({ status: 'stale', data: { archive: true, connected: false, reason: 'archive_not_configured' } })), null);
  assert.equal(vaultCount(vaultSection({ status: 'loading', data: answered, unconfirmed: true })), null, 'nor its retry');
  assert.equal(vaultCount(vaultSection({ status: 'error', data: answered })), null);
  assert.equal(vaultCount(vaultSection({ status: 'loading', data: answered })), 116, 'a confirmed count stays while it is read again');
  assert.equal(vaultCount(snapshot({ graph: { status: 'ready', data: { archive: true, connected: true, graph_stats: { document_count: 8 } } } }, true)), null);
  // A failed Overview read cannot prove documents: the Memory Vault stays the default.
  assert.equal(graphAuto({ sections: { overviewAlerts: { status: 'error', data: null } } }), null);
  assert.equal(graphAuto({ sections: { overviewAlerts: { status: 'ready', data: { graph: null } } } }), true);
  assert.equal(graphAuto({ sections: { overviewAlerts: { status: 'ready', data: { graph: { connected: true, reachable: true, graph_stats: { document_count: 1 } } } } } }), false);
  // The early documentary answer of this very refresh outranks any earlier section data, and an archive-shaped answer is never documentary.
  const staleDocuments = { overviewAlerts: { status: 'ready', data: { graph: { connected: true, reachable: true, graph_stats: { document_count: 7 } } } } };
  const early = value => new Map([['documentary', value]]);
  assert.equal(graphAuto({ sections: staleDocuments, early: early(null) }), true, 'a failed early read keeps the Vault default over stale data');
  assert.equal(graphAuto({ sections: staleDocuments, early: early({ connected: true, reachable: true, graph_stats: { document_count: 0 } }) }), true);
  assert.equal(graphAuto({ sections: staleDocuments, early: early({ connected: true, reachable: true, graph_stats: { document_count: 2 } }) }), false);
  assert.equal(graphAuto({ sections: staleDocuments, early: early({ connected: true, reachable: true, archive: true, graph_stats: { document_count: 9 } }) }), true, 'an archive-shaped answer is never documentary');
  assert.deepEqual(['overview', 'activity', 'access', 'settings'].map(tab => graphSource({ route: { tab, tier: null } })), [null, null, null, null]);
  assert.deepEqual([graphSource({ route: { tab: 'memory', tier: 'long' } }), graphSource({ route: { tab: 'memory', tier: 'short' } }), graphSource({ route: { tab: 'documents', tier: null } })], ['archive', null, 'documents']);
}
assert.throws(() => spaceRoute('rules'), /route/);
assert.throws(() => spaceRoute('overview', 'short'), /route/);
assert.equal(legacySpaceRoute('billing-api', spaceRoute('memory', 'long')), '#/spaces/billing-api/memory/long');
assert.equal(legacySpaceRoute('billing-api', spaceRoute('documents')), '#/spaces/billing-api/documents');
assert.throws(() => spaceRoute('documents', 'long'), /route/);
assert.throws(() => legacySpaceRoute('../<script>', spaceRoute()), /identity/);
// #1520: primary mapping is distinct from legacy accessory operational pages.
for (const [params, expected] of [
  [{}, spaceRoute()], [{ tab: 'overview' }, spaceRoute()],
  [{ tab: 'rules' }, spaceRoute('settings')], [{ tab: 'settings' }, spaceRoute('settings')],
  [{ tab: 'activity' }, spaceRoute('activity')],
  ...['short', 'mid', 'long'].map(tier => [{ tab: 'memory', tier }, spaceRoute('memory', tier)]),
  [{ tab: 'documents' }, spaceRoute('documents')], [{ tab: 'documents', panel: 'documents' }, spaceRoute('documents')],
  [{ tab: 'access' }, spaceRoute('access')],
]) assert.deepEqual(publicSpaceRoute({ spaceId: 'billing-api', ...params }), expected);
// #2122: `access` left the #1874 Settings aliases; it is the Space Access tab.
assert.equal(publicSettingsSection({ spaceId: 'billing-api', tab: 'access' }), null);
assert.equal(legacySpaceRoute('billing-api', spaceRoute('access')), '#/spaces/billing-api/access');
// #1874: per-space administration routes open Settings and name the section to focus.
for (const [params, section] of [[{ tab: 'backups' }, 'backups'], [{ tab: 'maintenance' }, 'maintenance']]) {
  assert.deepEqual(publicSpaceRoute({ spaceId: 'billing-api', ...params }), spaceRoute('settings'));
  assert.equal(publicSettingsSection({ spaceId: 'billing-api', ...params }), section);
  assert.equal(publicSettingsSection({ spaceId: '../x', ...params }), null);
}
for (const params of [{}, { tab: 'settings' }, { tab: 'rules' }, { tab: 'long', panel: 'overview' }, { tab: 'consolidation' }, { tab: 'toString' }, { tab: '__proto__' }]) {
  assert.equal(publicSettingsSection({ spaceId: 'billing-api', ...params }), null, JSON.stringify(params));
}
// #2121: each ontology route opens its content, never Settings.
for (const [params, expected] of [[{ tab: 'long', panel: 'ontology' }, spaceRoute('memory', 'long')], [{ tab: 'documents', panel: 'ontology' }, spaceRoute('documents')]]) {
  assert.deepEqual(publicSpaceRoute({ spaceId: 'billing-api', ...params }), expected);
  assert.equal(publicSettingsSection({ spaceId: 'billing-api', ...params }), null);
}
// The long-memory pages and the other Documents panels keep their complete renderer; the moved panels
// (long/documents, long/jobs) are redirected by the router before any renderer is chosen.
for (const panel of ['overview', 'jobs', 'documents']) {
  assert.equal(publicSpaceRoute({ spaceId: 'billing-api', tab: 'long', panel }), null);
}
for (const panel of ['overview']) {
  assert.equal(publicSpaceRoute({ spaceId: 'billing-api', tab: 'documents', panel }), null);
}
for (const [tab, expected] of [['long', spaceRoute('memory', 'long', null, true)], ['documents', spaceRoute('documents', null, null, true)]]) {
  const route = publicSpaceRoute({ spaceId: 'billing-api', tab, panel: 'graph' });
  assert.deepEqual(route, expected);
  assert.equal(publicSpaceHash('billing-api', route), `#/spaces/billing-api/${tab}/graph`);
  assert.deepEqual(publicSpaceRoute(publicSpaceParams('billing-api', route)), route);
}
assert.throws(() => spaceRoute('settings', null, null, true), /graph route/);
assert.equal(publicSpaceRoute({ spaceId: 'billing-api', tab: 'consolidation' }).activity.family, 'consolidation');
assert.equal(publicSpaceRoute({ spaceId: 'billing-api', tab: 'documents', panel: 'jobs' }).activity.source, 'documents');
assert.equal(publicSpaceRoute({ spaceId: 'billing-api', tab: 'long', panel: 'pending' }).activity.family, 'pending');
assert.equal(publicSpaceRoute({ spaceId: '../bad', tab: 'settings' }), null);
assert.equal(publicSpaceHash('billing-api', spaceRoute()), '#/spaces/billing-api');
assert.deepEqual(publicSpaceParams('billing-api', spaceRoute('memory', 'mid')), { spaceId: 'billing-api', tab: 'memory', tier: 'mid' });
assert.deepEqual(publicSpaceComposition(spaceRoute()).modules, ['long', 'graph', 'access', 'settings']);
assert.deepEqual(publicSpaceComposition(spaceRoute(), undefined, null, { access: false }).modules, ['long', 'graph', 'settings'], 'local mode composes no Access tab');
assert.equal(publicSpaceComposition(spaceRoute()).headerCountSource, 'documentary');
assert.equal(knownCount(undefined), null); assert.equal(knownCount(-1), null); assert.equal(knownCount(0), 0);

// #1872: changing criteria within Activity is a real ownership revision.
// The prior page cannot publish after the newer page or a Space/session exit.
{
  const old = deferred();
  const h = harness({ readers: { activity: { tab: 'activity', read: ctx => ctx.call('long_ingest_list', { offset: ctx.route.activity.offset }) } },
    callTool: async (tool, args) => tool === 'long_ingest_list'
      ? args.offset === 0 ? old.promise : { status: 'ok', offset: args.offset }
      : { status: 'ok', space_id: args.space_id } });
  const first = h.controller.select('activity', null, { source: 'documents' });
  await h.controller.select('activity', null, { source: 'documents', offset: 50 });
  old.resolve({ status: 'ok', offset: 0 }); await first;
  assert.equal(h.frame.sections.activity.data.offset, 50);
  assert.equal(h.frame.route.activity.offset, 50);
  h.end();
}
{
  const h = harness({ actions: { inspect: { run: ctx => ctx.readConsolidation('job-1872') } },
    callTool: async () => ({ status: 'running', space_id: 'other-space', job_id: 'job-1872' }) });
  assert.deepEqual(await h.controller.act('inspect'), { status: 'not_found' }, 'job-keyed reads cannot expose another Space');
  h.end();
}

// R1-F2: actual Activity + common-alert readers must share a refresh's
// observations, and inspector history must not refresh the entire Space.
{
  const calls = [], published = [];
  let heldPage = null, heldJob = null, observed = null, refusedInfo = null, jobReadStarted = null, heldMetadata = null;
  const inventory = { status: 'ok', captures: [], count: 0, capture_count: 0, file_count: 0, partial: false, has_more: false, limit: 25, offset: 0, read_at: '2026-11-05T12:00:00Z' };
  const h = harness({ route: { tab: 'activity' }, readers: {
    overviewAlerts: { tab: '*', read: ctx => readAlertSources(ctx) },
    activity: { tab: 'activity', read: async ctx => (observed = await readActivityMonitor(ctx, { limit: 50 })),
      select: async (ctx, previous, options) => (observed = await selectActivityMonitor(ctx, previous, options)) },
  }, callTool: async (tool, args) => {
    calls.push([tool, args]);
    if (tool === 'space_info') {
      if (heldMetadata) await heldMetadata.promise;
      return refusedInfo || { status: 'ok', space_id: 'billing-api', consolidation_queue: { space_id: 'billing-api', latest_jobs: [{ space_id: 'billing-api', job_id: 'observed', status: 'failed' }] } };
    }
    if (tool === 'graph_status') return { status: 'ok', connected: true, reachable: true, mid_archive_projection: {} };
    if (tool === 'long_pending_list') return inventory;
    if (tool === 'long_ingest_list') { if (args.offset === 100 && heldPage) await heldPage.promise; return { status: 'ok', jobs: [], count: 0, total: 0, offset: args.offset }; }
    if (tool === 'space_activity_operations') return { status: 'ok', rows: [], next_cursor: 'more' };
    if (tool === 'long_ingest_status') { if (heldJob) { const gate = heldJob; heldJob = null; jobReadStarted?.resolve(); await gate.promise; } return { status: 'not_found' }; }
    throw Error(`unexpected ${tool}`);
  } }, snapshot => published.push(snapshot));
  await h.controller.refresh();
  assert.equal(calls.filter(([tool]) => tool === 'space_info').length, 1, 'one shared metadata observation per refresh');
  assert.equal(calls.filter(([tool]) => tool === 'graph_status').length, 1, 'one shared eligibility read, not two');
  assert.equal(calls.filter(([tool]) => tool === 'long_pending_list').length, 1, 'one shared inventory read, not two');
  calls.length = 0; published.length = 0;
  await h.controller.select('activity', null, { job: 'observed', focus: 'consolidation:primary:observed' });
  assert.equal(h.frame.sections.activity.data.selected.row.id, 'observed');
  assert.equal(calls.length, 0, 'opening an observed row costs zero requests');
  await h.controller.select('activity', null, {});
  assert.equal(calls.length, 0, 'closing costs zero requests');
  assert(published.every(snapshot => snapshot.sections.activity.data?.rows.some(row => row.id === 'observed')), 'selection never withdraws the table');
  await h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 50 });
  assert.deepEqual(calls.map(([tool]) => tool).sort(), ['long_ingest_list', 'space_activity_operations', 'space_info'], 'one source page, one requester ledger page (#3156) and queue metadata only: no graph/header/alert/capture reread');
  assert.deepEqual(calls.find(([tool]) => tool === 'space_activity_operations')[1], { window: '30d', families: 'long_document', limit: 100, space_ids: 'billing-api' }, 'the ledger page is the first one: its cursor is never followed');
  calls.length = 0;
  await h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 50, job: 'missing' });
  assert.equal(h.frame.sections.activity.data.selected.status, 'unknown');
  assert.deepEqual(calls.map(([tool]) => tool), ['long_ingest_status'], 'one unseen job read, no fill loop');
  calls.length = 0;
  await h.controller.refresh({ section: 'activity' });
  assert.deepEqual(calls.map(([tool]) => tool), ['space_info', 'long_ingest_status'], 'explicit job refresh revalidates access without rereading the page or graph');
  heldPage = deferred();
  const oldPage = h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 100 });
  await h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 150 });
  heldPage.resolve(); await oldPage;
  assert.equal(h.frame.sections.activity.data.criteria.offset, 150);
  assert.equal(observed.criteria.offset, 150, "late pages cannot replace the action engine's current receipt either");
  await h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 150, job: 'missing' });
  const oldJob = deferred(); heldJob = oldJob; jobReadStarted = deferred();
  const focusedRefresh = h.controller.refresh({ section: 'activity' });
  await jobReadStarted.promise;
  await h.controller.refresh();
  const globalReceipt = observed;
  oldJob.resolve(); await focusedRefresh;
  assert.equal(observed, globalReceipt, 'a targeted read replaced by explicit refresh cannot replace the action receipt late');
  for (const refusal of [{ status: 'error', code: 'read_only' }, { status: 'error', reason: 'not_found' },
    { status: 'error', code: 'not_found' }, { status: 'error', reason: 'read_only' }, { status: 'error', code: 'access_denied' }]) {
    refusedInfo = null;
    await h.controller.refresh();
    refusedInfo = refusal;
    calls.length = 0;
    await h.controller.refresh({ section: 'activity' });
    assert.equal(h.frame.sections.activity.status, 'unauthorized', 'inspector refresh preserves typed access refusals');
    assert.equal(h.frame.sections.activity.data, null, 'revoked access withdraws the prior rows and selected detail');
    assert.deepEqual(calls.map(([tool]) => tool), ['space_info'], 'no job read follows refused current access');
  }
  refusedInfo = null; await h.controller.refresh();
  heldMetadata = deferred(); calls.length = 0;
  const accessRefresh = h.controller.refresh({ section: 'activity' });
  const callsBeforeClose = calls.length; published.length = 0;
  const closed = h.controller.select('activity', null, { source: 'documents', family: 'indexing', status: 'failed', offset: 150 });
  assert.equal(calls.length, callsBeforeClose, 'closing during metadata recheck adds no request');
  await closed;
  assert(published.every(snapshot => snapshot.sections.activity.data?.rows.some(row => row.id === 'observed')), 'closing during access recheck retains the table');
  refusedInfo = { status: 'access_denied' }; heldMetadata.resolve(); await accessRefresh;
  assert.equal(h.frame.sections.metadata.status, 'unauthorized', 'late access refusal survives closing the inspector');
  assert.equal(h.frame.sections.metadata.data, null, 'refused metadata is withdrawn');
  assert.deepEqual(calls.map(([tool]) => tool), ['space_info'], 'one shared observation and no job read after refusal');
  h.end();
}

// Existing refresh oracle owns the timer; this proves frame-flight coalescing
// and no implicit Settings read, including partial/unknown metadata.
{
  let secret = 0; const selections = [];
  const h = harness({ onSelect: next => selections.push(next), readers: { secret: { tab: 'settings', read: async ctx => { secret++; return ctx.call('space_rules'); } } } });
  const one = h.controller.refresh(), two = h.controller.refresh();
  assert.equal(one, two);
  await one;
  assert.equal(secret, 0); assert.equal(h.calls.length, 1);
  assert.equal(h.frame.sections.secret.status, 'idle');
  await h.controller.select('settings');
  await h.controller.select('settings');
  assert.deepEqual(selections, [spaceRoute('settings')], 'one history notification per actual selection');
  assert.equal(secret, 1); assert.equal(h.frame.sections.secret.status, 'ready');
  await h.controller.select('memory', 'mid');
  assert.equal(secret, 1); assert.equal(h.frame.sections.secret.data, null);
  h.end(); assert.equal(h.crumbs, null);
  await h.controller.select('overview');
  assert.deepEqual(selections, [spaceRoute('settings'), spaceRoute('memory', 'mid')], 'an ended mount cannot navigate');
  assert.equal((await h.controller.refresh()).skipped, true);
}

// #1512 frame readers feed the shared header on every tab. They are read on
// entry and explicit refresh, never by automatic cycles (#1513 budget), and a
// tab switch keeps their data without re-reading it. An in-flight read is not
// discarded by a switch; the mount/session end still discards a late answer.
assert.throws(() => harness({ readers: { graph: { tab: 'header', read: async () => ({ status: 'ok' }) } } }), /reader/);
{
  let reads = 0, gate = null;
  const h = harness({ readers: { graph: { tab: 'frame', read: async ctx => {
    reads++;
    if (gate) await gate.promise;
    return { ...(await ctx.call('graph_status', { include_graph: true })), read: reads };
  } } } });
  await h.controller.refresh();
  assert.equal(reads, 1); assert.equal(h.frame.sections.graph.data.read, 1);
  await h.controller.refresh({ automatic: true });
  assert.equal(reads, 1, 'automatic cycles never read frame data');
  const switched = h.controller.select('settings');
  assert.equal(h.frame.sections.graph.data.read, 1, 'header data survives tab selection');
  await switched;
  assert.equal(reads, 1, 'a tab switch keeps frame data without re-reading it');
  assert.equal(h.frame.sections.graph.status, 'ready');
  gate = deferred();
  const flight = h.controller.refresh();
  const next = h.controller.select('activity');
  assert.equal(reads, 2, 'an in-flight frame read is not restarted');
  gate.resolve(); await Promise.all([flight, next]);
  assert.equal(h.frame.route.tab, 'activity');
  assert.equal(h.frame.sections.graph.status, 'ready'); assert.equal(h.frame.sections.graph.data.read, 2);
  gate = deferred();
  const late = h.controller.refresh();
  h.end(); gate.resolve(); await late.catch(() => {});
  assert.equal(h.frame.sections.graph.data.read, 2, 'no late frame data after the mount ends');
}
{
  // A first frame read still in flight is neither duplicated by a tab switch
  // nor discarded by it.
  let reads = 0;
  const gate = deferred();
  const h = harness({ readers: { graph: { tab: 'frame', read: async () => { reads++; await gate.promise; return { status: 'ok', read: reads }; } } } });
  const first = h.controller.refresh();
  const next = h.controller.select('settings');
  assert.equal(reads, 1, 'no duplicate frame read while the first is in flight');
  gate.resolve(); await Promise.all([first, next]);
  assert.equal(h.frame.sections.graph.data.read, 1);
  h.end();
}
{
  // A failed frame read is retried by a tab switch, never by automatic cycles.
  let reads = 0, fail = true;
  const h = harness({ readers: { graph: { tab: 'frame', read: async () => { reads++; return { status: fail ? 'error' : 'ok' }; } } } });
  await h.controller.refresh().catch(() => {});
  assert.equal(h.frame.sections.graph.status, 'error');
  await h.controller.refresh({ automatic: true }).catch(() => {});
  assert.equal(reads, 1);
  fail = false;
  await h.controller.select('memory', 'mid');
  assert.equal(reads, 2); assert.equal(h.frame.sections.graph.status, 'ready');
  h.end();
}

// A transport/reader can ignore AbortSignal. Full host identity and revision
// guards must still discard the continuation on route/session replacement.
for (const edge of ['route', 'session']) {
  const pending = deferred(); let paints = 0;
  const h = harness({ callTool: () => pending.promise, publish: () => { paints++; } });
  const flight = h.controller.refresh();
  const before = paints;
  if (edge === 'route') h.invalidate();
  if (edge === 'session') h.end();
  pending.resolve({ status: 'ok', space_id: 'billing-api', description: 'Late secret' });
  await flight;
  assert.equal(paints, before, `${edge}: no stale publication`);
  h.end();
}
{
  const old = deferred(), fresh = deferred(); let calls = 0;
  const h = harness({ callTool: () => (++calls === 1 ? old.promise : fresh.promise) });
  const first = h.controller.refresh();
  const next = h.controller.select('settings');
  fresh.resolve({ status:'ok', space_id:'billing-api', description:'New tab' });
  await next;
  old.resolve({ status:'ok', space_id:'billing-api', description:'Old tab secret' });
  await first;
  assert.equal(h.frame.route.tab, 'settings');
  assert.equal(h.frame.sections.metadata.data.description, 'New tab');
  h.end();
}
{
  let mismatch = false;
  const h = harness({ readers: { child: { tab: 'overview', read: async ctx => {
    try { await ctx.call('space_info', { space_id: 'other-space' }); } catch { mismatch = true; }
    return { status: 'partial' };
  } } } });
  await h.controller.refresh();
  assert.equal(mismatch, true); assert.equal(h.calls.length, 1);
  assert.equal(h.frame.sections.child.status, 'partial');
  h.end();
}
{
  let phase = 'ok', actionCalls = 0;
  const pending = deferred();
  const h = harness({ callTool: async () => phase === 'ok' ? { status: 'ok', space_id: 'billing-api' } : typeof phase === 'string' ? { status: phase } : phase,
    actions: { write: { allowed: who => who.permissions.includes('write'), run: async () => { actionCalls++; } },
      inspect: { run: () => pending.promise } } });
  await h.controller.refresh(); phase = 'error';
  await assert.rejects(h.controller.refresh(), /refresh failed/);
  assert.equal(h.frame.sections.metadata.status, 'stale');
  phase = { status:'error', message:"Access denied to space 'billing-api'" }; await assert.rejects(h.controller.refresh());
  assert.equal(h.frame.sections.metadata.status, 'unauthorized');
  assert.equal(h.frame.sections.metadata.data, null);
  assert.equal((await h.controller.act('write'))?.status, 'unavailable'); assert.equal(actionCalls, 0);
  const action = h.controller.act('inspect');
  assert.equal((await h.controller.act('inspect')).status, 'unavailable');
  h.end(); pending.resolve({ status: 'ok', secret: 'old session' });
  assert.deepEqual(await action, { status: 'stale' });
}
{
  // #2772: an action in flight says so. It is not enabled again until it settles, so its caller can still offer a way
  // back to it (the Ask palette's trigger) without starting a second run.
  const pending = deferred();
  const h = harness({ callTool: async () => ({ status: 'ok', space_id: 'billing-api' }), actions: { inspect: { run: () => pending.promise } } });
  await h.controller.refresh();
  assert.deepEqual({ ...h.frame.actions.inspect }, { enabled: true, pending: false });
  const action = h.controller.act('inspect');
  assert.deepEqual({ ...h.frame.actions.inspect }, { enabled: false, pending: true });
  assert.equal((await h.controller.act('inspect')).status, 'unavailable');
  pending.resolve({ status: 'ok' });
  assert.deepEqual(await action, { status: 'ok' });
  assert.deepEqual({ ...h.frame.actions.inspect }, { enabled: true, pending: false });
  h.end();
}
}

// #1515: the SHORT reading model, reader and consolidation action (pure
// logic). The component itself is proved in admin_space_short_1515.spec.mjs.
export async function verifySpaceShort() {
  const note = (name, extra = {}) => ({ filename: name, timestamp: '2026-10-11T12:00:00Z', agent: 'a', category: 'todo', tags: [], content: name, ...extra });
  // Contract vocabulary: every segment is a frame tier with a canonical deep link.
  assert.deepEqual(TIER_SEGMENTS.map(s => s.value), ['short', 'mid', 'long']);
  for (const { value } of TIER_SEGMENTS) assert.equal(legacySpaceRoute('billing-api', spaceRoute('memory', value)), `#/spaces/billing-api/memory/${value}`);
  // Notes: only plain objects, filename identity, hostile text kept literal, tags filtered.
  assert.equal(cleanNote(null), null); assert.equal(cleanNote([1]), null); assert.equal(cleanNote('x'), null);
  const hostile = cleanNote(note('h.md', { content: '<img src=x onerror=alert(1)>', tags: ['ok', 3, '', null] }));
  assert.equal(hostile.content, '<img src=x onerror=alert(1)>'); assert.deepEqual([...hostile.tags], ['ok']);
  // Stable sort: equal keys fall back to newest, then filename, in both directions.
  const same = ['c', 'a', 'b'].map(name => cleanNote(note(`${name}.md`, { agent: 'z' })));
  assert.deepEqual(sortNotes(same, { key: 'agent', order: 'desc' }).map(n => n.filename), ['a.md', 'b.md', 'c.md']);
  assert.deepEqual(sortNotes(same, { key: 'agent', order: 'asc' }).map(n => n.filename), ['a.md', 'b.md', 'c.md']);
  const dated = [cleanNote(note('o.md', { timestamp: '2026-10-01T00:00:00Z' })), cleanNote(note('n.md', { timestamp: '2026-10-09T00:00:00Z' }))];
  assert.deepEqual(sortNotes(dated, { key: 'time', order: 'asc' }).map(n => n.filename), ['o.md', 'n.md']);
  // Date buckets nest (7 days includes today); an unreadable timestamp matches none.
  const now = Date.parse('2026-10-11T12:00:00Z');
  assert.deepEqual(noteValues(cleanNote(note('t.md', { timestamp: '2026-10-11T08:00:00Z' })), 'date', now), ['today', 'week', 'month']);
  assert.deepEqual(noteValues(cleanNote(note('u.md', { timestamp: 'nope' })), 'date', now), []);
  // Coverage never overclaims: complete only without has_more; the cap is stated.
  // #1943 design review: everything loaded and unfiltered needs no status.
  assert.equal(coverage({ loaded: 12, shown: 12, hasMore: false, limit: 100, filtered: false, serverTotal: 12 }).text, '');
  assert.equal(coverage({ loaded: 12, shown: 3, hasMore: false, limit: 100, filtered: true, serverTotal: 12 }).text, '3 of 12 notes');
  assert.equal(coverage({ loaded: 12, shown: 0, hasMore: false, limit: 100, filtered: true, serverTotal: 12 }).text, '0 of 12 notes');
  assert.equal(coverage({ loaded: 0, shown: 0, hasMore: false, limit: 100, filtered: true, serverTotal: 0 }).text, '');
  const partial = coverage({ loaded: 100, shown: 3, hasMore: true, limit: 100, filtered: true, serverTotal: 412 });
  assert.equal(partial.complete, false); assert.match(partial.text, /3 of the newest 100 loaded notes/); assert.equal(partial.canLoadMore, true);
  assert.equal(coverage({ loaded: 0, shown: 0, hasMore: true, limit: 100, filtered: true, serverTotal: 412 }).text, '0 loaded notes match');
  assert.equal(coverage({ loaded: 100, shown: 100, hasMore: true, limit: 100, filtered: false, serverTotal: 412 }).text, 'Newest 100 of 412 loaded');
  const capped = coverage({ loaded: SHORT_CAP, shown: SHORT_CAP, hasMore: true, limit: SHORT_CAP, filtered: false, serverTotal: null });
  assert.equal(capped.canLoadMore, false); assert.match(capped.note, /Only the newest 500 notes/);
  assert.deepEqual([100, 400, 500, 900, NaN].map(nextLimit), [200, 500, 500, 500, 200]);
  // #2176: a later read proves a note gone only where it covers SHORT. A read that was cut covers notes newer than its
  // oldest note; one older (or as old) may only have moved past the limit and is not gone. A complete read covers all.
  const at = (name, timestamp) => cleanNote(note(name, { timestamp }));
  const n1 = at('n1.md', '2026-10-11T12:00:00Z'), n2 = at('n2.md', '2026-10-11T11:00:00Z'), n3 = at('n3.md', '2026-10-11T10:00:00Z');
  const n4 = at('n4.md', '2026-10-11T09:00:00Z'), odd = at('odd.md', 'nope');
  const cut = notesRead => ({ notes: notesRead, hasMore: true }), whole = notesRead => ({ notes: notesRead, hasMore: false });
  assert.equal(readCovers(cut([n1, n3]), n2), true); assert.equal(readCovers(cut([n1, n3]), n3), false);
  assert.equal(readCovers(cut([n1, n3]), n4), false); assert.equal(readCovers(cut([n1, n3]), odd), false);
  assert.equal(readCovers(whole([n1]), n4), true); assert.equal(readCovers(null, n1), false); assert.equal(readCovers(cut([]), n1), false);
  assert.deepEqual(departedNotes(cut([n1, n2, n3]), cut([n1, n3, n4])).map(n => n.key), ['n2.md'], 'a batch took n2');
  assert.deepEqual(departedNotes(cut([n1, n2, n3]), cut([at('n0.md', '2026-10-11T13:00:00Z'), n1, n2])).map(n => n.key), [],
    'n3 only moved past the limit when a newer note arrived');
  assert.deepEqual(departedNotes(whole([n1, n2, odd]), whole([n1])).map(n => n.key), ['n2.md', 'odd.md']);
  assert.deepEqual(departedNotes(null, whole([n1])), []); assert.deepEqual(departedNotes(whole([n1]), { status: 'error' }), []);
  assert.equal(SHORT_PAGE, 100);
  // Reader: SHORT only; unknown shapes are errors; refusals keep their shape; has_more marks the subset.
  const store = createShortStore();
  const reader = createShortReader(store);
  const calls = [];
  const context = (tier, result) => ({ route: { tab: 'memory', tier }, call: async (tool, args) => { calls.push([tool, args]); return result; } });
  assert.equal((await reader.read(context('mid', {}))).status, 'empty'); assert.deepEqual(calls, []);
  assert.equal((await reader.read(context('short', { status: 'ok', notes: 'x' }))).status, 'error');
  assert.equal((await reader.read(context('short', { status: 'error', message: "Access denied to space 'billing-api'" }))).status, 'error');
  assert.equal((await reader.read(context('short', undefined))).status, 'error');
  const ok = await reader.read(context('short', { status: 'ok', has_more: true, notes: [note('a.md'), note('a.md'), null, note('b.md')] }));
  assert.equal(ok.status, 'partial'); assert.deepEqual(ok.notes.map(n => n.filename), ['a.md', 'b.md']); assert.equal(ok.hasMore, true);
  assert.deepEqual(calls.at(-1), ['live_read', { limit: 100 }]);
  store.set({ limit: 200 });
  assert.equal((await reader.read(context('short', { status: 'ok', has_more: false, notes: [] }))).status, 'empty');
  assert.deepEqual(calls.at(-1), ['live_read', { limit: 200 }]);
  // Consolidation: same request as the Portal launcher; scope and rights are explicit.
  const rights = consolidationRights({ client_name: ' ops ', permissions: ['read', 'write'] });
  assert.deepEqual({ ...rights }, { write: true, manage: false, agent: 'ops' });
  const person = { auth_mode: 'browser', client_name: 'user@example.org', permissions: ['manage'] };
  assert.deepEqual({ ...consolidationRights(person) }, { write: true, manage: true, agent: '', browser: true });
  assert.equal(consolidationRights({ ...person, permissions: ['read', 'write'] }).write, false);
  // #1943 SH-2: the total is named only for the browser session's fixed all-agent scope;
  // a known zero reads "Nothing to consolidate" and disables the action, as in the reference.
  const control = (identity, waiting) => ({ ...consolidateControl(consolidationRights(identity), waiting) });
  assert.deepEqual(control(person, 412), { label: 'Consolidate 412 notes', nothing: false });
  assert.deepEqual(control(person, 1), { label: 'Consolidate 1 note', nothing: false });
  assert.deepEqual(control(person, 0), { label: 'Nothing to consolidate', nothing: true });
  for (const waiting of [null, undefined, 2.5, -1]) assert.deepEqual(control(person, waiting), { label: 'Consolidate', nothing: false });
  assert.deepEqual({ ...consolidateControl(rights, 412) }, { label: 'Consolidate', nothing: false }, 'an agent session defaults to its own notes, whose count is unknown');
  for (const waiting of [412, 0]) assert.deepEqual(control({ client_name: 'ops', permissions: ['admin'] }, waiting), { label: 'Consolidate', nothing: false });
  for (const waiting of [412, 0]) assert.deepEqual(control({ ...person, permissions: ['read', 'write'] }, waiting), { label: 'Consolidate', nothing: false });
  // #1943 SH-3: preview drops the list marker after a line break; first-line and inline dashes stay.
  assert.equal(notePreview('Keep the invoice decision visible.\n- Use decimal amounts\n- Preserve the currency code'),
    'Keep the invoice decision visible. · Use decimal amounts · Preserve the currency code');
  assert.equal(notePreview('- first\r\n\r\n  - second\nthird - fourth\n-fifth'), '- first · second · third - fourth · -fifth');
  assert.equal(notePreview('<b>x</b>\n- y'), '<b>x</b> · y');

  assert.equal(consolidationRights({ permissions: ['read'] }).write, false); assert.equal(consolidationRights(null).write, false);
  // #2915: the caller of a local deployment consolidates its own notes or every agent's on a common space
  // (its profile admits mid_consolidate); the same descriptor without the hint or the caller kind is no right.
  {
    const previous = globalThis.toolCapabilityHint;
    globalThis.toolCapabilityHint = localProfileHint();
    try {
      assert.deepEqual({ ...consolidationRights(LOCAL_CALLER) }, { write: true, manage: true, agent: 'local' });
      assert.deepEqual({ ...consolidateControl(consolidationRights(LOCAL_CALLER), 412) }, { label: 'Consolidate', nothing: false });
      const { caller_kind: _kind, ...unmarked } = LOCAL_CALLER;
      assert.deepEqual({ ...consolidationRights(unmarked) }, { write: false, manage: false, agent: 'local' });
      const local = consolidationAction(() => LOCAL_CALLER), requests = [];
      const ctx = { call: async (tool, args) => { requests.push([tool, args]); return { status: 'queued' }; } };
      assert.equal(local.allowed(LOCAL_CALLER), true);
      assert.equal((await local.run(ctx, { scope: 'all' })).status, 'queued');
      assert.equal((await local.run(ctx, { scope: 'mine' })).status, 'queued');
      assert.deepEqual(requests, [['bank_consolidate', { agent: '' }], ['bank_consolidate', { agent: 'local' }]]);
    } finally { globalThis.toolCapabilityHint = previous; }
    assert.equal(consolidationRights(LOCAL_CALLER).write, false, 'without the page hint nothing is offered');
  }
  assert.deepEqual([...CONSOLIDATION_SCOPES], ['mine', 'all']);
  const sent = [];
  const run = (identity, input, result) => consolidationAction(() => identity).run({ call: async (tool, args) => { sent.push([tool, args]); return result; } }, input);
  const admin = { client_name: 'ops', permissions: ['admin'] };
  assert.equal((await run(admin, { scope: 'all' }, { status: 'running' })).status, 'running');
  assert.equal((await run(admin, { scope: 'mine' }, { status: 'queued' })).status, 'queued');
  assert.deepEqual(sent, [['bank_consolidate', { agent: '' }], ['bank_consolidate', { agent: 'ops' }]]);
  for (const [identity, input] of [[{ client_name: 'ops', permissions: ['write'] }, { scope: 'all' }], [{ permissions: ['admin'] }, { scope: 'mine' }],
    [{ client_name: 'ops', permissions: ['read'] }, { scope: 'mine' }], [admin, { scope: 'everything' }], [admin, undefined]]) {
    assert.equal((await run(identity, input, { status: 'running' })).status, 'refused');
  }
  assert.equal(sent.length, 2, 'refused scopes never reach the server');
  const failed = await run(admin, { scope: 'all' }, { status: 'error', message: 'Lane busy' });
  assert.deepEqual({ ...failed }, { status: 'error', message: 'Lane busy' });
  assert.match((await run(admin, { scope: 'all' }, { status: 'ok' })).message, /outcome is unknown/);
  assert.equal(consolidationAction(() => admin).allowed({ permissions: ['read'] }), false);
  // Store: one observable state; subscribers are notified once per change and can leave.
  const events = []; const stop = store.subscribe(() => events.push(store.get().query));
  store.set({ query: 'x' }); stop(); store.set({ query: 'y' });
  assert.deepEqual(events, ['x']);
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  await verifySpaceBase();
  await verifySpaceShort();
  console.log('Space base lifecycle: ok');
}
