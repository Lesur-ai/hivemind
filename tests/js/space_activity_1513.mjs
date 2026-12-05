import assert from 'node:assert/strict';
import { readActivity, readActivityMonitor, selectActivityMonitor, captureOperation, selectRecentActivity, operation, laneOperations, journalWindow, validJournal } from '../../frontend/portal/src/shell/space-base/activity-data.js';
import { activityCriteria, activityHash, operationActivity } from '../../frontend/portal/src/shell/space-base/activity-route.js';
import { publicSpaceRoute, publicSpaceHash } from '../../frontend/portal/src/shell/space-base/public-route.js';
import { createActivityActions } from '../../frontend/portal/src/shell/space-base/activity-actions.js';

const identity = { spaceId: 'demo', sessionGeneration: 1, epoch: 1 };
const failed = { job_id: 'same', space_id: 'demo', status: 'failed', agent: '', requested_by: 'owner', started_at: '2026-10-31T09:00:00Z', finished_at: '2026-10-31T09:01:00Z' };
const lane = { space_id: 'demo', latest_jobs: [failed], queued_jobs: [{ ...failed, job_id: 'queued', status: 'queued' }], running_job: { ...failed, status: 'running', progress: { notes_done: 2, notes_total: 3 } }, manual_compaction: { ...failed, kind: 'manual_compaction' } };
const rows = laneOperations(lane, 'demo');
assert.equal(rows.filter(r => r.key === 'consolidation:primary:same').length, 1);
assert.equal(rows.find(r => r.family === 'consolidation' && r.id === 'same').status, 'running');
assert.equal(rows.find(r => r.family === 'consolidation' && r.id === 'same').percent, null, 'note counts are not a reported percentage');
assert.equal(rows.find(r => r.family === 'compaction').percent, null);
assert.equal(operation('indexing', { job_id: 'x', status: 'running', progress_percent: 101 }, 'primary').percent, null);
assert.equal(operation('indexing', { job_id: 'x', status: 'running' }, 'primary').actor, null);
assert.equal(operation('indexing', { job_id: 'x', status: 'running', progress: { phase: 'embedding' } }, 'primary').step, 'Creating embeddings', 'reported progress phase remains available when current_step is absent');
const snapshot = { status: 'ok', rows: rows.concat(operation('indexing', { job_id: 'same', status: 'succeeded', updated_at: '2027-01-01T00:00:00Z' }, 'primary')), coverage: [{ source: 'queue', partial: true }], errors: [] };
assert.equal(selectRecentActivity(snapshot, 2).operations.length, 2);
assert.equal(selectRecentActivity(snapshot, 2).operations[0].active, true, 'active work pinned above newer terminal work');
assert.equal(selectRecentActivity(snapshot, 2).partial, true);
assert.deepEqual(selectRecentActivity(snapshot, 50), selectRecentActivity(snapshot, 50));
assert.throws(() => selectRecentActivity(snapshot, 0), RangeError);
assert.throws(() => selectRecentActivity(snapshot, 51), RangeError);
assert.throws(() => selectRecentActivity(snapshot), RangeError);
let current = true, calls = [], permissions = ['read', 'manage'];
const ctx = { identity, isCurrent: () => current, call: async (tool, args) => { calls.push({ tool, args });
  if (tool === 'space_info') return { status: 'ok', space_id: 'demo', consolidation_queue: { ...lane, running_job: null, queued_jobs: [] } };
  if (tool === 'graph_status') return { status: 'ok', connected: true };
  if (tool === 'long_ingest_list') return { status: 'ok', jobs: [{ job_id: 'index', status: args.status || 'succeeded' }], total: 12, count: 1, offset: 0 };
  if (tool === 'long_ingest_status') return { job_id: args.job_id, status: 'running' };
  if (tool === 'bank_consolidate') return { status: 'unknown' };
  return { status: 'cancelled', job_id: args.job_id };
} };
const read = await readActivity(ctx, { limit: 3 });
assert.equal(calls.filter(c => c.tool === 'long_ingest_list').length, 3);
assert(calls.filter(c => c.tool === 'long_ingest_list').every(c => c.args.limit <= 50));
assert(read.coverage.some(c => c.partial));
calls = [];
await readActivity({ ...ctx, automatic: true }, { limit: 3, graphObservation: { status: 'ok', connected: true } });
assert(!calls.some(c => c.tool === 'graph_status'), 'automatic cycles do not poll LONG status');
const malformed = await readActivity({ ...ctx, call: async tool => tool === 'graph_status'
  ? { status: 'ok', connected: true } : { status: 'ok', jobs: 'not-a-list' } }, { limit: 3 });
assert.equal(malformed.status, 'partial'); assert.equal(malformed.rows.length, 0); assert(malformed.errors.length);
const metadataFailure = await readActivity({ ...ctx, call: async (tool, args) => tool === 'space_info'
  ? { status: 'error' } : ctx.call(tool, args) }, { limit: 3 });
assert.equal(metadataFailure.status, 'partial', 'generic metadata failures preserve bounded source observations');
assert(metadataFailure.rows.some(row => row.family === 'indexing'));
assert.deepEqual(journalWindow(operation('consolidation', failed)), { from: failed.started_at, to: failed.finished_at });
assert.equal(journalWindow(operation('consolidation', { ...failed, finished_at: null })), null);
assert.equal(validJournal({ status: 'ok', entries: [{ notes: [{}] }] }, 20), false);
const old = operation('consolidation', failed, 'primary');
let latest = { rows: [old] };
const actions = createActivityActions({ identity: () => ({ permissions, client_name: 'owner' }), latest: () => latest });
calls = [];
assert.equal((await actions.retry.run(ctx, { row: old, receipt: {} })).status, 'stale');
assert.equal(calls.length, 0);
assert.equal((await actions.retry.run(ctx, { row: old, receipt: latest })).status, 'unknown');
assert.deepEqual(calls.at(-1), { tool: 'bank_consolidate', args: { agent: '' } }, 'preserve explicit global scope');
const count = calls.length;
assert.equal((await actions.retry.run(ctx, { row: old, receipt: latest })).status, 'blocked');
assert.equal(calls.length, count, 'unknown outcome cannot be replayed');
const indexed = operation('indexing', { job_id: 'index', status: 'running' }, 'primary');
latest = { rows: [indexed] }; permissions = ['read'];
assert.equal((await actions.cancel.run(ctx, { row: indexed, receipt: latest })).status, 'unavailable');
permissions = ['write']; current = false;
assert.equal((await actions.cancel.run(ctx, { row: indexed, receipt: latest })).status, 'stale');
current = true;
const archive = operation('indexing', { job_id: 'index', status: 'running' }, 'archive');
latest = { rows: [archive] };
assert.equal((await actions.cancel.run(ctx, { row: archive, receipt: latest })).status, 'unavailable');
// A permission/session or receipt change while the preflight awaits never
// reaches the effect. This cannot be covered by the synchronous stale oracle.
let release;
const held = new Promise(resolve => { release = resolve; });
latest = { rows: [indexed] }; const beforeReceipt = latest;
const delayed = { ...ctx, call: async tool => { if (tool === 'long_ingest_status') { await held; return { job_id: 'index', status: 'running' }; } throw Error('mutation after invalidation'); } };
const pending = actions.cancel.run(delayed, { row: indexed, receipt: beforeReceipt });
latest = { rows: [indexed] }; release();
assert.equal((await pending).status, 'stale');
latest = { rows: [indexed] };
const revoked = { ...ctx, call: async tool => { if (tool === 'long_ingest_status') { permissions = ['read']; return { job_id: 'index', status: 'running' }; } throw Error('mutation after revocation'); } };
assert.equal((await actions.cancel.run(revoked, { row: indexed, receipt: latest })).status, 'unavailable');
// #1613: the route's read tier does not hide this space's qualified cancel.
// This capability grants no consolidation/SHORT authoring authority.
permissions = ['read']; calls = [];
latest = { rows: [indexed], graphObservation: { portal_actions: { long_ingest_cancel: true } } };
assert.equal(actions.cancel.allowed({ permissions }), true);
assert.equal(actions.retry.allowed({ permissions }), false);
assert.equal((await actions.cancel.run(ctx, { row: indexed, receipt: latest })).status, 'cancelled');
assert.equal(calls.filter(call => call.tool === 'long_ingest_cancel').length, 1);
const deniedNative = createActivityActions({ identity: () => ({ permissions }), latest: () => latest });
assert.equal((await deniedNative.cancel.run({ ...ctx, call: async (tool, args) => tool === 'long_ingest_cancel'
  ? { status: 'error', code: 'access_denied' } : ctx.call(tool, args) }, { row: indexed, receipt: latest })).status, 'refused');
current = false;
await assert.rejects(readActivity(ctx, { limit: 1 }), /Stale/);
// #1872: existing harness, additional oracle is server-side Activity criteria,
// independent source pages and explicit unknown detail, rather than old panels.
current = true; calls = [];
const monitorContext = { ...ctx, route: { activity: { source: 'documents', family: 'indexing', status: 'failed',
  batch_id: 'batch-1', source_path: 'manual/a.md', offset: 50, job: 'missing' } }, call: async (tool, args) => {
  calls.push({ tool, args });
  if (tool === 'space_info') return { status: 'ok', space_id: 'demo', consolidation_queue: lane };
  if (tool === 'graph_status') return { status: 'ok', connected: true, mid_archive_projection: {} };
  if (tool === 'long_ingest_list') return { status: 'ok', jobs: [], count: 0, total: 51, offset: args.offset };
  if (tool === 'long_ingest_status') return { status: 'not_found' };
  throw Error(`unexpected ${tool}`);
} };
const monitor = await readActivityMonitor(monitorContext, { limit: 50 });
const history = calls.filter(c => c.tool === 'long_ingest_list');
assert.equal(history.length, 1, 'one explicit filtered source page, no fill loop');
assert.deepEqual(history[0].args, { limit: 50, offset: 50, status: 'failed', batch_id: 'batch-1' }, 'source path is a page filter, not an unsupported tool argument');
assert.equal(monitor.selected.status, 'unknown', 'missing bounded history never implies success');
assert.equal(monitor.history[0].scope, 'primary');
assert.equal(monitor.history[0].offset, 50);
assert(monitor.errors.some(message => message.includes('history incomplete')), 'a hole before the reported end is incomplete history, never an empty inventory');
assert(!calls.some(c => c.args?.archive), 'document criteria cannot select the Vault');
const capture = { archive: true, preimage_id: 'demo/_mid_preimages/capture', files: [{ bank_path: 'a.md', sha256: 'a'.repeat(64), state: 'failed', job_history: 'not_in_window' }], pending_file_count: 3, failures: 4, blocked: 1, error: 'provider refused' };
const inventory = { status: 'ok', captures: [capture], count: 1, capture_count: 1, file_count: 3, partial: false, has_more: true,
  offset: 0, limit: 25, read_at: '2026-11-05T12:00:00Z', automation: { archive_enabled: true } };
const captureRow = captureOperation(capture);
const malformedCapture = await readActivityMonitor({ ...monitorContext, route: { activity: { source: 'vault', family: 'capture' } },
  call: async (tool, args) => tool === 'long_pending_list' ? { ...inventory, captures: [{ ...capture, files: [{ bank_path: {} }] }] } : monitorContext.call(tool, args) }, { limit: 50 });
assert.equal(malformedCapture.pending, null, 'malformed file metadata is unavailable, never an actionable capture');
assert(malformedCapture.errors.some(message => message.includes('inventory unavailable')));
permissions = ['manage']; latest = { rows: [captureRow], pending: inventory }; calls = [];
const captureContext = { ...ctx, call: async (tool, args) => {
  calls.push({ tool, args });
  if (tool === 'long_pending_list') return structuredClone(inventory);
  if (tool === 'mid_archive_retry') return { status: 'error', transport_unconfirmed: true };
  throw Error(tool);
} };
assert.equal((await actions.captureRetry.run(captureContext, { row: captureRow, receipt: latest })).status, 'unknown');
assert.deepEqual(calls.at(-1), { tool: 'mid_archive_retry', args: { preimage_id: capture.preimage_id } }, 'capture-wide target, never an individual file');
latest = { ...latest };
assert.equal((await actions.captureRetry.run(captureContext, { row: captureRow, receipt: latest })).status, 'blocked', 'refresh cannot replay an ambiguous capture request');
const guardedRetry = () => createActivityActions({ identity: () => ({ permissions }), latest: () => latest }).captureRetry;
const beforeRetry = latest;
let releaseCapture;
const captureGate = new Promise(resolve => { releaseCapture = resolve; });
const waiting = { ...captureContext, call: async () => { await captureGate; return inventory; } };
const staleCapture = guardedRetry().run(waiting, { row: captureRow, receipt: beforeRetry });
latest = { ...latest }; releaseCapture();
assert.equal((await staleCapture).status, 'stale');
permissions = ['manage'];
assert.equal((await guardedRetry().run({ ...captureContext, call: async () => { permissions = ['read']; return inventory; } }, { row: captureRow, receipt: latest })).status, 'unavailable', 'revocation during inventory preflight stops retry');
permissions = ['manage'];
assert.equal((await guardedRetry().run({ ...captureContext, call: async () => ({ ...inventory, captures: [{ ...capture, failures: 5 }] }) }, { row: captureRow, receipt: latest })).status, 'changed', 'old capture evidence cannot authorize a changed capture');
assert.equal(activityHash('demo', { source: 'vault', family: 'capture', capture: capture.preimage_id }), '#/spaces/demo/activity?source=vault&family=capture&capture=demo%2F_mid_preimages%2Fcapture');
assert.equal(publicSpaceHash('demo', publicSpaceRoute({ spaceId: 'demo', tab: 'activity', query: 'source=vault&family=indexing&job=same&offset=50' })), '#/spaces/demo/activity?source=vault&family=indexing&offset=50&job=same');
assert.equal(publicSpaceRoute({ spaceId: 'demo', tab: 'documents', panel: 'jobs' }).activity.source, 'documents');
assert.equal(activityCriteria({ offset: -1, source: 'other', family: 'other', status: 'other' }).offset, 0);
calls = [];
await readActivityMonitor({ ...monitorContext, route: { activity: { source: 'vault', family: 'indexing', job: 'same' } } }, { limit: 50 });
assert(calls.filter(c => ['long_ingest_list', 'long_ingest_status'].includes(c.tool)).every(c => c.args.archive === true), 'Vault status and pages never address primary jobs');
// R1-F3/F4: the legacy pending destination included document source versions,
// and legacy captures keep their documentary destination identity.
const sha = 'b'.repeat(64);
const documentJobs = [
  { job_id: 'new-success', source_path: 'settled.md', sha256: sha, status: 'succeeded' },
  { job_id: 'old-failure', source_path: 'settled.md', sha256: sha, status: 'failed' },
  { job_id: 'pending-document', source_path: 'waiting.md', sha256: sha, status: 'queued' },
  { job_id: 'old-duplicate', source_path: 'waiting.md', sha256: sha, status: 'failed' },
  { job_id: 'capture-job', source_path: '.hivemind/mid-archive/a', status: 'failed' },
];
const pendingDocuments = await readActivityMonitor({ ...monitorContext, route: { activity: { family: 'pending' } }, call: async (tool, args) => {
  if (tool === 'long_ingest_list') return { status: 'ok', jobs: documentJobs, count: documentJobs.length, total: 99, offset: 0 };
  if (tool === 'long_pending_list') return inventory;
  return monitorContext.call(tool, args);
} }, { limit: 50 });
assert.deepEqual(pendingDocuments.rows.filter(row => row.family === 'indexing').map(row => row.id), ['pending-document'], 'pending versions retain latest path+SHA, exclude settled versions and capture jobs');
assert.equal(pendingDocuments.pendingDocuments.limit, 50);
await assert.rejects(readActivityMonitor({ ...monitorContext, route: { activity: { family: 'pending' } }, call: async tool => {
  if (tool === 'space_info') return { status: 'ok', space_id: 'demo', consolidation_queue: lane };
  if (tool === 'graph_status') return { status: 'ok', connected: true };
  return { status: 'error' };
} }, { limit: 50, previous: pendingDocuments }), /Retained capture inventory unavailable/, 'failed inventory refresh must retain the previous receipt as stale, never replace it with empty history');

assert.equal(captureOperation({ ...capture, archive: false }).scope, 'primary', 'legacy capture destination is Documents');
// R1-F1: analytics op identities are not Graph ids or archive job ids.
assert.deepEqual(operationActivity({ family: 'long_document', op: 'destination:graph-job_123' }), { source: 'documents', family: 'indexing', job: 'graph-job_123' });
assert.equal(operationActivity({ family: 'long_document', op: 'destination:submission_123' }).job, '', 'an ambiguous submission has no replayable or inspectable Graph id');
assert.deepEqual(operationActivity({ family: 'long_archive', op: capture.preimage_id }), { family: 'capture', capture: capture.preimage_id });
// R1-F5: server resets failure counts after acceptance; a new timestamp is
// distinct evidence even if the next failed attempt reaches the old count.
let currentCapture = { ...capture, files: capture.files.map(file => ({ ...file, state: 'paused' })),
  diagnostic: { phase: 'indexing', reason: 'schema_failure', bank_path: 'a.md', preimage_id: capture.preimage_id, observed_at: '2026-11-05T12:00:00Z' }, next_attempt_at: null };
let currentInventory = { ...inventory, captures: [currentCapture] }, retryCalls = 0;
const exact = createActivityActions({ identity: () => ({ permissions: ['manage'] }), latest: () => latest });
const retryContext = { ...ctx, call: async tool => tool === 'long_pending_list' ? currentInventory
  : (retryCalls++, { status: 'ok', outcome: 'accepted', resumed: true }) };
function retryReceipt() { const row = captureOperation(currentCapture); latest = { rows: [row], pending: currentInventory }; return { row, receipt: latest }; }
assert.equal((await exact.captureRetry.run(retryContext, retryReceipt())).status, 'accepted');
assert.equal((await exact.captureRetry.run(retryContext, retryReceipt())).status, 'blocked');
currentCapture = { ...currentCapture, diagnostic: { ...currentCapture.diagnostic, observed_at: '2026-11-05T12:30:00Z' } };
currentInventory = { ...currentInventory, captures: [currentCapture] };
assert.equal((await exact.captureRetry.run(retryContext, retryReceipt())).status, 'accepted');
assert.equal(retryCalls, 2, 'only the genuinely changed failed attempt permits another explicit gesture');
// R2-L1: an explicit refusal is not an ambiguous admitted attempt. A fresh
// intentional gesture may retry after its external cause was resolved.
let reply = { status: 'error', outcome: 'refused', resumed: false, failure_reason: 'destination_unpinned' };
const refused = createActivityActions({ identity: () => ({ permissions: ['manage'] }), latest: () => latest });
let refusalDispatches = 0;
const refusedContext = { ...retryContext, call: async tool => tool === 'long_pending_list' ? currentInventory : (refusalDispatches++, reply) };
assert.equal((await refused.captureRetry.run(refusedContext, retryReceipt())).status, 'refused');
reply = { status: 'ok', outcome: 'accepted', resumed: true };
assert.equal((await refused.captureRetry.run(refusedContext, retryReceipt())).status, 'accepted', 'a known refusal permits a later explicit gesture on unchanged capture evidence');
assert.equal(refusalDispatches, 2);
assert.equal((await refused.captureRetry.run(refusedContext, retryReceipt())).status, 'blocked', 'the admitted attempt remains consumed');
assert.equal(refusalDispatches, 2);
for (const malformed of [{ status: 'error', outcome: 'refused', resumed: true }, { status: 'error', outcome: 'refused' }]) {
  const guarded = createActivityActions({ identity: () => ({ permissions: ['manage'] }), latest: () => latest });
  const malformedContext = { ...retryContext, call: async tool => tool === 'long_pending_list' ? currentInventory : malformed };
  assert.equal((await guarded.captureRetry.run(malformedContext, retryReceipt())).status, 'unknown', 'a contradictory or incomplete refusal is not proof that no effect ran');
  assert.equal((await guarded.captureRetry.run(refusedContext, retryReceipt())).status, 'blocked', 'an ambiguous refusal cannot be replayed after a successful-looking reply becomes available');
}
// #3156: Graph jobs carry no requester; the operations ledger records it
// (#3098). Additional oracle: the join, its read budget and degraded modes.
const dest = n => n.repeat(32);
const ledgerRow = (job, requested_by, more = {}) => ({ family: 'long_document', op_id: `${dest('d')}:${job}`, space_id: 'demo', requested_by, ...more });
const ledgerRows = [ledgerRow('index', 'codex'), ledgerRow('twice', 'a'), ledgerRow('twice', 'b', { op_id: `${dest('e')}:twice` }),
  ledgerRow('other-space', 'x', { space_id: 'other' }), ledgerRow('bad-op', 'x', { op_id: 'bad-op' }), ledgerRow('archived', 'x', { family: 'long_archive' }), 'junk'];
const indexJobs = ['index', 'twice', 'other-space', 'bad-op', 'archived', 'anonymous'].map(job_id => ({ job_id, status: 'succeeded' }));
let ledger = async () => ({ status: 'ok', rows: ledgerRows });
const joinContext = { ...ctx, call: async (tool, args) => {
  if (['space_info', 'long_ingest_status'].includes(tool)) return ctx.call(tool, args);
  calls.push({ tool, args });
  if (tool === 'space_activity_operations') return ledger();
  if (tool === 'graph_status') return { status: 'ok', connected: true, mid_archive_projection: {} };
  if (tool === 'long_ingest_list') return { status: 'ok', jobs: indexJobs, count: indexJobs.length, total: indexJobs.length, offset: 0 };
  throw Error(`unexpected ${tool}`);
} };
const actors = result => Object.fromEntries(result.rows.filter(row => row.family === 'indexing').map(row => [`${row.scope}:${row.id}`, row.actor]));
calls = [];
const joined = await readActivity(joinContext, { limit: 10 });
assert.deepEqual(calls.filter(c => c.tool === 'space_activity_operations').map(c => c.args), [{ window: '30d', families: 'long_document', limit: 100 }],
  'one ledger page, no cursor; the controller pins space_ids');
assert.equal(calls.length, 9, 'budget: space_info + graph_status + 3 pages per LONG scope + one ledger page');
assert.equal(actors(joined)['primary:index'], 'codex', 'the recorded caller of the indexing operation');
for (const id of ['twice', 'other-space', 'bad-op', 'archived', 'anonymous']) assert.equal(actors(joined)[`primary:${id}`], null, `${id} keeps an unknown requester`);
assert.equal(actors(joined)['archive:index'], null, 'Vault jobs are never joined to document operations');
assert.equal(joined.status, 'ok');
assert(joined.coverage.some(c => c.source === 'requesters' && !c.partial && /30 days/.test(c.description)));
for (const answer of [async () => ({ status: 'unavailable', reason: 'index_warming' }), async () => { throw Error('down'); },
  async () => ({ status: 'ok', rows: 'none' }), () => new Promise(() => {})]) {
  ledger = answer;
  const started = Date.now();
  const degraded = await readActivity(joinContext, { limit: 10 });
  assert(Date.now() - started < 6000, 'a slow ledger is abandoned after its deadline');
  assert.equal(degraded.status, 'ok', 'the ledger never makes the history partial');
  assert.equal(degraded.rows.filter(row => row.family === 'indexing').length, 12, 'every indexing row is still shown');
  assert(Object.values(actors(degraded)).every(actor => actor === null));
  assert(degraded.coverage.some(c => c.source === 'requesters' && /unavailable/.test(c.description)));
}
ledger = async () => ({ status: 'ok', rows: ledgerRows });
calls = [];
await readActivityMonitor({ ...joinContext, route: { activity: { source: 'vault', family: 'indexing' } } }, { limit: 50 });
await readActivity({ ...joinContext, call: async (tool, args) => tool === 'graph_status' ? { status: 'error' } : joinContext.call(tool, args) }, { limit: 10 });
assert(!calls.some(c => c.tool === 'space_activity_operations'), 'no ledger read without a document scope read');
const route = { activity: { source: 'documents', family: 'indexing', job: 'index' } };
const selection = await readActivityMonitor({ ...joinContext, route }, { limit: 50 });
assert.equal(selection.selected.row.actor, 'codex');
const refreshed = await selectActivityMonitor({ ...joinContext, route, call: async (tool, args) => tool === 'long_ingest_status'
  ? { job_id: 'index', status: 'running' } : joinContext.call(tool, args) }, selection, { refresh: true });
assert.equal(refreshed.selected.row.status, 'running');
assert.equal(refreshed.selected.row.actor, 'codex', 'a refreshed job keeps the joined requester');
console.log('SV-ACTIVITY selector/action guards passed');
