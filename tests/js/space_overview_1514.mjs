// Existing BASE/ACTIVITY tests own host lifecycle and selector ordering.
// These additional oracles cover Overview's source semantics and effects.
import assert from 'node:assert/strict';
const data = await import(process.env.OVERVIEW_DATA_MODULE || '../../frontend/portal/src/shell/space-base/overview-data.js');
const { createOverviewActions } = await import(process.env.OVERVIEW_ACTIONS_MODULE || '../../frontend/portal/src/shell/space-base/overview-actions.js');
const { createDismissalStore } = await import(process.env.OVERVIEW_DISMISSAL_MODULE || '../../frontend/portal/src/shell/space-base/alert-dismissal.js');
const { createSpaceController } = await import(process.env.OVERVIEW_CONTROLLER_MODULE || '../../frontend/portal/src/shell/space-base/controller.js');
const { createActivityActions, createCaptureRecovery } = await import('../../frontend/portal/src/shell/space-base/activity-actions.js');
const { captureOperation } = await import('../../frontend/portal/src/shell/space-base/activity-data.js');
// #2157: the 30-day history, flow captions and recent rows left with the former Overview content.
// R2: actual consolidation and decorated authorship envelopes, adjacent headed lists.
const envelope = '---\nconsolidated_at: "2026-10-31"\nnotes_processed: 9\nmode: surgical_edit\noperations_applied: 2\noperations_failed: 0\nauthorship_sources_version: 1\nauthorship_sources: [{"subject":"private-ref"}]\n---\n';
const brief = data.synthesisBrief(envelope + '# Current focus\nThe billing migration\npreserves decimal amounts.\n\n## Decisions\n- Use Decimal\n- Keep EUR\n## Next\nContinue pilot');
assert.deepEqual(brief, { available: true, date: '2026-10-31', excerpt: 'The billing migration preserves decimal amounts.',
  lead: [{ type: 'paragraph', text: 'The billing migration preserves decimal amounts.' }], sections: [
  { title: 'Decisions', blocks: [{ type: 'list', items: ['Use Decimal', 'Keep EUR'] }] },
  { title: 'Next', blocks: [{ type: 'paragraph', text: 'Continue pilot' }] },
] });
assert.equal(data.synthesisBrief('---\nconsolidated_at: secret').available, false);
assert.deepEqual(data.synthesisBrief('## Next\n1. First\n2. Second\n+ Third').sections,
  [{ title: 'Next', blocks: [{ type: 'list', items: ['1. First', '2. Second', '+ Third'] }] }]);
const capture = id => ({ preimage_id: `demo/${id}`, pending_file_count: 3, failures: 2, blocked: 1, error: 'inference_timeout', files: [{ bank_path: 'activeContext.md' }] });
const captures = { read_at: '2026-11-05T12:00:00Z', status: 'ok', captures: [capture('a'), capture('b')], count: 2, limit: 25, offset: 0, partial: true, has_more: true, automation: { archive_enabled: true } };
assert.equal(data.validCaptures(captures), true); assert.equal(data.validCaptures({ ...captures, count: 100 }), false);
assert.equal(data.validCaptures(captures, 'another'), false);
assert.equal(data.validJobs({ status: 'ok', jobs: [{ status: 'running', job_id: 'not-failed' }], count: 1, total: 1, offset: 0 }), false);
const job = (job_id, more = {}) => ({ space_id: 'demo', job_id, status: 'failed', agent: 'owner', ...more });
const info = { status: 'ok', space_id: 'demo', hive_status_label: 'unsafe', created_at: '2026-01-01',
  automatic_consolidation: { state: 'blocked', pending_job: 'failed-job' },
  consolidation_queue: { space_id: 'demo', latest_jobs: [job('failed-job'), job('partial-job', { status: 'succeeded', result: { status: 'partial' } })], manual_compaction: job('compact', { kind: 'manual_compaction', result: { recovery_required: true } }) } };
const sources = { info, graph: { status: 'ok', connected: true, reachable: false, mid_automation: { archive_enabled: false } }, captures: { ...captures, automation: { archive_enabled: false, archive_eligibility: 'global_pause' } },
  failed: { status: 'ok', jobs: [job('long-failure')], offset: 0, count: 1, total: 300 }, failedStale: true, errors: [] };
const catalogue = data.alertCatalogue(sources, 'demo'); assert.equal(catalogue.length, 9);
assert.deepEqual(catalogue.map(a => a.severity), [...catalogue.map(a => a.severity)].sort((a, b) => ['danger', 'warning', 'information'].indexOf(a) - ['danger', 'warning', 'information'].indexOf(b)));
assert.match(catalogue.find(a => a.kind === 'captures-blocked').detail, /At least 2/);
assert.match(catalogue.find(a => a.kind === 'documents-failed').detail, /At least 1/);
assert.equal(data.alertCatalogue({ ...sources, info: { ...info, consolidation_queue: { space_id: 'other', latest_jobs: info.consolidation_queue.latest_jobs } } }, 'demo').some(a => a.kind === 'consolidation-failed'), false);
// #1966: conditions concerning the current tab stay in view, the others are grouped, and none is ever lost.
{
  const kindsOf = list => list.map(a => a.kind), every = kindsOf(catalogue);
  const byKind = (a, b) => a.kind.localeCompare(b.kind, 'en');
  const routes = [undefined, { tab: 'overview' }, { tab: 'activity' }, { tab: 'settings' }, { tab: 'documents' },
    { tab: 'memory', tier: 'short' }, { tab: 'memory', tier: 'mid' }, { tab: 'memory', tier: 'long' }, { tab: 'memory' }];
  for (const route of routes) for (const limit of [undefined, 0, 1, 2, 9, 100]) {
    const { visible, grouped } = data.arrangeAlerts(catalogue, route, limit);
    assert.deepEqual([...visible, ...grouped].sort(byKind), [...catalogue].sort(byKind), `nothing lost or duplicated ${JSON.stringify(route)} ${limit}`);
    for (const part of [visible, grouped]) assert.deepEqual(part.map(a => a.severity), [...part.map(a => a.severity)].sort((a, b) => ['danger', 'warning', 'information'].indexOf(a) - ['danger', 'warning', 'information'].indexOf(b)));
    if (limit !== undefined) assert(visible.length <= limit, `cap respected ${JSON.stringify(route)} ${limit}`);
  }
  // Whole-Space tabs show everything unless the viewport caps it; the cap keeps the most severe first.
  for (const route of [undefined, { tab: 'overview' }, { tab: 'activity' }, { tab: 'settings' }, { tab: 'memory' }]) {
    assert.deepEqual(kindsOf(data.arrangeAlerts(catalogue, route).visible), every);
    assert.deepEqual(data.arrangeAlerts(catalogue, route).grouped, []);
  }
  // A cap that is not a number must never hide anything.
  for (const limit of [NaN, null, 'abc', Infinity]) assert.deepEqual(kindsOf(data.arrangeAlerts(catalogue, { tab: 'overview' }, limit).visible), every, `limit ${limit}`);
  const capped = data.arrangeAlerts(catalogue, { tab: 'overview' }, 1);
  assert.deepEqual(kindsOf(capped.visible), every.slice(0, 1)); assert.deepEqual(kindsOf(capped.grouped), every.slice(1));
  // Documents is about LONG; Memory is about its own tier. Off-topic conditions are grouped, not removed.
  const long = data.arrangeAlerts(catalogue, { tab: 'documents' });
  assert.deepEqual(kindsOf(long.visible).sort(), ['captures-blocked', 'documents-failed', 'long-unreachable', 'mesh-unsafe', 'transfer-off']);
  assert.deepEqual(kindsOf(long.grouped).sort(), ['automatic-paused', 'compaction-failed', 'consolidation-failed', 'consolidation-partial']);
  assert.deepEqual(kindsOf(data.arrangeAlerts(catalogue, { tab: 'memory', tier: 'short' }).visible).sort(),
    ['automatic-paused', 'consolidation-failed', 'consolidation-partial', 'mesh-unsafe']);
  assert.deepEqual(kindsOf(data.arrangeAlerts(catalogue, { tab: 'memory', tier: 'mid' }).grouped).sort(), ['documents-failed', 'long-unreachable']);
  // A condition this module does not know is never treated as off-topic.
  const unknown = { kind: 'future-condition', severity: 'warning', title: 'Future', detail: 'x', occurrence: [1] };
  assert.deepEqual(data.arrangeAlerts([unknown], { tab: 'documents' }).visible, [unknown]);
  assert.deepEqual(data.arrangeAlerts([unknown], { tab: 'documents' }, 0).grouped, [unknown]);
  assert.equal(data.alertScope(unknown), null);
  assert.equal(data.alertScope(catalogue.find(a => a.kind === 'consolidation-failed')), 'SHORT · MID');
  assert.equal(data.alertScope(catalogue.find(a => a.kind === 'captures-blocked')), 'MID · LONG');
  assert.deepEqual(data.severityCounts(catalogue), { danger: catalogue.filter(a => a.severity === 'danger').length,
    warning: catalogue.filter(a => a.severity === 'warning').length, information: catalogue.filter(a => a.severity === 'information').length });
  // Dates come only from source facts already read; a condition without one shows none.
  const observedOn = day => data.alertCatalogue({ ...sources,
    info: { ...info, consolidation_queue: { space_id: 'demo', latest_jobs: [job('failed-job', { finished_at: `2026-10-${day}T08:05:00Z` }),
      job('partial-job', { status: 'succeeded', result: { status: 'partial' }, finished_at: `2026-10-${day}T08:06:00Z` })],
    manual_compaction: job('compact', { kind: 'manual_compaction', result: { recovery_required: true }, finished_at: `2026-10-${day}T08:07:00Z` }) } },
    captures: { ...captures, captures: [{ ...capture('a'), created_at: `2026-10-${day - 2}T10:00:00Z` }, { ...capture('b'), created_at: `2026-10-${day - 1}T10:00:00Z` }] },
    failed: { status: 'ok', jobs: [job('long-failure', { updated_at: `2026-11-01T09:30:00Z` })], offset: 0, count: 1, total: 1 }, failedStale: false }, 'demo');
  const dated = observedOn(31);
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'consolidation-failed')), 'Failed 31 Oct 2026, 08:05 UTC');
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'consolidation-partial')), 'Completed 31 Oct 2026, 08:06 UTC');
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'compaction-failed')), 'Last attempt 31 Oct 2026, 08:07 UTC');
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'captures-blocked')), 'Oldest capture 29 Oct 2026, 10:00 UTC');
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'documents-failed')), 'Latest failure 1 Nov 2026, 09:30 UTC');
  assert.equal(data.alertWhen(dated.find(a => a.kind === 'transfer-off')), null);
  assert.equal(data.alertWhen(catalogue.find(a => a.kind === 'captures-blocked')), null, 'no invented date when the source has none');
  // Dismissal identity never depends on the displayed date: the same condition observed a day later keeps its id (so a hidden
  // alert stays hidden), while documents-failed deliberately keys on its failure time (a new failure shows again).
  const redated = observedOn(30);
  assert.notEqual(data.alertWhen(redated.find(a => a.kind === 'consolidation-failed')), data.alertWhen(dated.find(a => a.kind === 'consolidation-failed')), 'the fixtures really differ in date');
  const store = await createDismissalStore({ instance: 'https://portal.test', caller: { user_id: 'viewer-1', auth_type: 'token' }, spaceId: 'demo', storage: null });
  const ids = async list => Object.fromEntries((await store.identify(list)).map(a => [a.kind, a.id]));
  const first = await ids(dated), second = await ids(redated);
  for (const kind of ['consolidation-failed', 'consolidation-partial', 'compaction-failed', 'captures-blocked']) {
    assert(first[kind], `${kind} present`); assert.equal(first[kind], second[kind], `${kind} identity is date-free`);
  }
}
// #2806: only a validated first page with unfinished files proves a waiting capture.
{
  const transfer = (inventory, graph = sources.graph) =>
    data.alertCatalogue({ ...sources, graph, captures: inventory }, 'demo').find(a => a.kind === 'transfer-off');
  const paused = sources.captures;
  const empty = { ...paused, captures: [], count: 0, capture_count: 0, file_count: 0, partial: false, has_more: false };
  const projectionOnly = { ...sources.graph, mid_archive_projection: { readable: true, pending: 9 } };
  for (const inventory of [null, empty, { ...empty, partial: true }, { ...paused, count: 99 },
    { ...paused, captures: [capture('a'), { ...capture('b'), preimage_id: 'other/b' }] }]) {
    assert.equal(transfer(inventory, projectionOnly), undefined);
  }
  const notice = transfer(paused);
  assert.equal(notice.action, 'inspect-captures');
  assert.match(notice.detail, /paused for this instance/);
  for (const [archive_eligibility, reason] of [['space_disabled', /turned off for this space/], ['not_allowlisted', /outside the configured/]]) {
    const spacePolicy = transfer({ ...paused, automation: { archive_enabled: false, archive_eligibility } });
    assert.match(spacePolicy.detail, reason);
    assert.notDeepEqual(spacePolicy.occurrence, notice.occurrence);
  }
  assert.equal(transfer(captures), undefined, 'fresh enabled policy overrides the cached graph policy');
  assert(transfer(paused, { ...sources.graph, mid_automation: { archive_enabled: true } }), 'fresh pause overrides a cached enabled policy');
  assert(transfer({ ...paused, automation: undefined }), 'older inventory replies can use the graph policy');
}
const autoCompaction = { ...info, consolidation_queue: { space_id: 'demo', latest_jobs: [job('auto', { status: 'succeeded', result: { auto_compaction: { status: 'error' } } })] } };
assert(data.alertCatalogue({ ...sources, info: autoCompaction }, 'demo').some(a => a.kind === 'compaction-failed'));
let current = true, permissions = ['manage'], receipt = { ...sources, captures, activity: { rows: [] } }, calls = [];
const ctx = { identity: { spaceId: 'demo' }, isCurrent: () => current, call: async (tool, args) => {
  calls.push([tool, args]);
  if (tool === 'long_pending_list') return captures;
  if (tool === 'space_info') return { ...info, hive_status_label: 'local_only', consolidation_queue: { space_id: 'demo' } };
  if (tool === 'graph_status') return { status: 'ok', connected: true, reachable: true };
  if (tool === 'mid_archive_retry') return args.preimage_id.endsWith('/a') ? { status: 'ok', outcome: 'accepted', resumed: true } : { status: 'error', outcome: 'refused', resumed: false };
  if (tool === 'bank_consolidate') return { status: 'queued', space_id: 'demo', job_id: 'accepted' };
  return { status: 'ok' };
} };
const identity = () => ({ permissions, client_name: 'owner', token_hash: 'synthetic-token-owner' });
let actions = createOverviewActions({ identity, latest: () => receipt });
assert.equal((await actions.overviewCaptures.run(ctx, { receipt: { ...receipt } })).status, 'stale'); assert.equal(calls.length, 0);
permissions = ['write']; assert.equal((await actions.overviewCaptures.run(ctx, { receipt })).status, 'unavailable'); assert.equal(calls.length, 0);
permissions = ['manage']; let result = await actions.overviewCaptures.run(ctx, { receipt });
assert.equal(result.status, 'partial'); assert.deepEqual(result.outcomes.map(x => x.outcome), ['accepted', 'refused']);
const again = await actions.overviewCaptures.run(ctx, { receipt });
assert.deepEqual(again.outcomes.map(item => item.outcome), ['not_resent', 'refused']);
assert.equal(calls.filter(c => c[0] === 'mid_archive_retry').length, 3, 'only the explicitly refused capture may be intentionally retried');
assert.deepEqual(calls.filter(c => c[0] === 'mid_archive_retry').map(c => c[1].preimage_id), ['demo/a', 'demo/b', 'demo/b']);
calls = [];
const revoke = { ...ctx, call: async (tool, args) => { permissions = ['read']; return ctx.call(tool, args); } };
// #2157 removed the Overview Consolidate button and its action; a right lost during the check still stales the send.
assert.equal(actions.overviewConsolidate, undefined);
permissions = ['write']; actions = createOverviewActions({ identity, latest: () => receipt });
assert.equal((await actions.overviewSend.run(revoke, { receipt })).status, 'stale'); assert(!calls.some(c => c[0] === 'long_push'));
permissions = ['manage'];
calls = []; actions = createOverviewActions({ identity, latest: () => receipt });
const lost = { ...ctx, call: async (tool, args) => { if (tool === 'long_push') { calls.push([tool, args]); throw Error('lost'); } return ctx.call(tool, args); } };
assert.equal((await actions.overviewSend.run(lost, { receipt })).status, 'unknown');
assert.equal((await actions.overviewSend.run(lost, { receipt })).status, 'blocked'); assert.equal(calls.filter(c => c[0] === 'long_push').length, 1);
permissions = ['read']; calls = [];
const nativeReceipt = { ...receipt, graph: { ...receipt.graph, portal_actions: { long_push: true } } };
const nativeSend = createOverviewActions({ identity, latest: () => nativeReceipt });
assert.equal(nativeSend.overviewSend.allowed(identity()), true);
assert.equal((await nativeSend.overviewSend.run(lost, { receipt: nativeReceipt })).status, 'unknown');
assert.equal(calls.filter(c => c[0] === 'long_push').length, 1);
permissions = ['manage'];
let finish;
const held = new Promise(resolve => { finish = resolve; });
actions = createOverviewActions({ identity, latest: () => receipt });
calls = []; const previous = receipt;
const flight = actions.overviewCaptures.run({ ...ctx, call: async (tool, args) => { if (tool === 'long_pending_list') await held; return ctx.call(tool, args); } }, { receipt });
receipt = { ...receipt }; finish(); assert.equal((await flight).status, 'stale'); assert(!calls.some(c => c[0] === 'mid_archive_retry'));
receipt = previous;
// #1872 R1-F6: one mount ledger spans the alert's bulk gesture and Activity.
// An uncertain admitted capture cannot be replayed through the other surface,
// even when later reads contain different failure metadata.
{
  const recovery = createCaptureRecovery();
  const bulk = createOverviewActions({ identity, latest: () => receipt, captureRecovery: recovery });
  const lostCapture = { ...ctx, call: async (tool, args) => tool === 'mid_archive_retry' ? { transport_unconfirmed: true } : ctx.call(tool, args) };
  const outcome = await bulk.overviewCaptures.run(lostCapture, { receipt });
  assert(outcome.outcomes.every(item => item.outcome === 'unknown'));
  const capture = { ...captures.captures[0], archive: true, failures: 99 };
  const row = captureOperation(capture), inventory = { ...captures, captures: [capture], count: 1 };
  const observed = { rows: [row], pending: inventory };
  const single = createActivityActions({ identity, latest: () => observed, captureRecovery: recovery });
  calls = [];
  assert.equal((await single.captureRetry.run(ctx, { row, receipt: observed })).status, 'blocked');
  assert.equal(calls.length, 0, 'another surface and fresh evidence cannot replay an uncertain target');
  const savedReceipt = receipt, fresh = { ...capture, preimage_id: 'demo/fresh' };
  const mixed = { ...inventory, captures: [capture, fresh], count: 2 };
  receipt = { ...receipt, captures: mixed };
  const selected = [];
  const mixedResult = await bulk.overviewCaptures.run({ ...ctx, call: async (tool, args) => {
    if (tool === 'long_pending_list') return mixed;
    selected.push(args.preimage_id); return { status: 'ok', outcome: 'accepted', resumed: true };
  } }, { receipt });
  assert.deepEqual(mixedResult.outcomes.map(item => item.outcome), ['not_resent', 'accepted']);
  assert.deepEqual(selected, ['demo/fresh'], 'a mixed bulk gesture never replays its uncertain member');
  receipt = savedReceipt;
}
// R2-E1: a mixed bulk bypasses the all-contained early return. Changed capture
// evidence cannot rearm its ambiguous ID while a genuinely fresh peer is sent.
{
  const recovery = createCaptureRecovery(), first = capture('a'), fresh = capture('fresh');
  let inventory = { ...captures, captures: [first], count: 1 };
  const dispatched = [];
  const context = { ...ctx, call: async (tool, args) => {
    if (tool === 'long_pending_list') return structuredClone(inventory);
    dispatched.push(args.preimage_id);
    return dispatched.length === 1 ? { transport_unconfirmed: true } : { status: 'ok', outcome: 'accepted', resumed: true };
  } };
  const run = () => recovery.run(context, { inventory, captures: inventory.captures, current: () => true, permitted: () => true });
  assert.equal((await run()).outcomes[0].outcome, 'unknown');
  inventory = { ...captures, captures: [{ ...first, diagnostic: { observed_at: '2026-11-05T13:00:00Z' } }, fresh] };
  const mixed = await run();
  assert.deepEqual(mixed.outcomes, [{ id: 'demo/a', outcome: 'not_resent' }, { id: 'demo/fresh', outcome: 'accepted' }]);
  assert.deepEqual(dispatched, ['demo/a', 'demo/fresh'], 'mixed bulk must never dispatch the ambiguous target again');
}
// R1-F2: refresh after dispatch must preserve that result and account for
// the second selected capture without sending it under an obsolete receipt.
let sent, releaseResponse; const dispatched = new Promise(resolve => { sent = resolve; });
const response = new Promise(resolve => { releaseResponse = resolve; });
actions = createOverviewActions({ identity, latest: () => receipt }); calls = [];
const racing = actions.overviewCaptures.run({ ...ctx, call: async (tool, args) => {
  if (tool === 'mid_archive_retry') { calls.push([tool, args]); sent(); await response; return { status: 'ok', outcome: 'accepted', resumed: true }; }
  return ctx.call(tool, args);
} }, { receipt });
await dispatched; receipt = { ...receipt }; releaseResponse();
const recorded = await racing;
assert.equal(recorded.status, 'partial'); assert.deepEqual(recorded.outcomes.map(o => o.outcome), ['accepted', 'not_resent']);
assert.equal(calls.filter(c => c[0] === 'mid_archive_retry').length, 1);
receipt = previous;
// R1-F3: real server result vocabulary, including real transport ambiguity.
for (const [reply, expected] of [
  [{ status: 'queued', space_id: 'demo', errors: 0 }, 'queued'],
  [{ status: 'ok', space_id: 'demo', errors: 2, error_details: ['failed'] }, 'partial'],
  [{ status: 'queued', space_id: 'demo', errors: 1 }, 'partial'],
  [{ status: 'read_only' }, 'refused'],
  [{ status: 'error', transport_unconfirmed: true, outcome: 'refused' }, 'unknown'],
  [{ status: 'error', message: 'Internal server error' }, 'unknown'],
  [{ status: 'ok', errors: 'invalid' }, 'unknown'],
]) {
  const checked = createOverviewActions({ identity, latest: () => receipt });
  assert.equal(checked.overviewSend.allowed(identity()), true);
  assert.equal((await checked.overviewSend.run({ ...ctx, call: (tool, args) => tool === 'long_push' ? Promise.resolve(reply) : ctx.call(tool, args) }, { receipt })).status, expected);
  assert.equal(checked.overviewSend.allowed(identity()), false);
}
// R1-F1/F7: these are the two actual unbound server shapes, not a fake
// failed-job partial page. Neither shape has readable document history.
const partialInventory = { ...captures, capture_count: null, file_count: null };
for (const graph of [{ status: 'ok', connected: false }, { status: 'ok', connected: false, bound: false, embedded: true }]) {
  const reads = [];
  const observed = await data.readAlertSources({ ...ctx, call: async tool => {
    reads.push(tool); return tool === 'space_info' ? info : tool === 'graph_status' ? graph : tool === 'long_pending_list' ? partialInventory : null;
  } });
  assert(!reads.includes('long_ingest_list'));
  assert.equal(observed.errors.length, 0); assert.equal(observed.documentHistory, 'not_configured');
  assert.equal(observed.status, 'partial'); assert.deepEqual(observed.captures, partialInventory);
  assert(!data.alertCatalogue(observed, 'demo').some(a => a.kind === 'long-unreachable'));
}
const sourceCalls = []; await data.readAlertSources({ ...ctx, automatic: true, call: async tool => { sourceCalls.push(tool); return null; } }, sources.graph);
assert(!sourceCalls.includes('graph_status'));

const memory = new Map(), storage = { getItem: key => memory.get(key), setItem: (key, value) => memory.set(key, value) };
const opts = { instance: 'https://instance', spaceId: 'demo', caller: identity(), storage };
let store = await createDismissalStore(opts), identified = await store.identify(catalogue);
store.dismiss(identified[0].id); assert.equal(store.hidden(identified[0].id), true);
store = await createDismissalStore(opts); assert.equal(store.hidden(identified[0].id), true);
assert.equal((await createDismissalStore({ ...opts, spaceId: 'another' })).hidden(identified[0].id), false);
assert.equal((await createDismissalStore({ ...opts, instance: 'https://another' })).hidden(identified[0].id), false);
assert.equal((await createDismissalStore({ ...opts, caller: { client_name: 'owner', token_hash: 'another-token' } })).hidden(identified[0].id), false);
assert.equal((await createDismissalStore({ ...opts, caller: { client_name: 'owner' } })).hidden(identified[0].id), false);
const changed = await store.identify([{ ...catalogue[0], occurrence: ['new-failure'] }]); assert.equal(store.hidden(changed[0].id), false);
store.reconcile([]); assert.equal(store.hidden(identified[0].id), false);
store.dismiss(identified[0].id); store.restore(); assert.equal(store.hidden(identified[0].id), false);
assert(!JSON.stringify([...memory]).includes('Consolidation')); assert(!JSON.stringify([...memory]).includes('owner'));
store = await createDismissalStore({ ...opts, storage: { getItem() { throw Error('denied'); }, setItem() { throw Error('denied'); } } });
store.dismiss(identified[0].id); assert.equal(store.hidden(identified[0].id), true);
store = await createDismissalStore({ ...opts, storage: { getItem: () => '{corrupt', setItem() { throw Error('denied'); } } }); store.restore();

// Multi-tab source and plural analytics transport preserve the BASE scope fence.
let snapshot; const transport = [], mount = { spaceId: 'demo', view: 'fixture', sessionGeneration: 1, epoch: 1, isCurrent: () => true, container: { isConnected: true } };
const controller = createSpaceController({ mount, spaceId: 'demo', identity, publish: value => { snapshot = value; }, breadcrumb() {},
  callTool: async (tool, args) => { transport.push([tool, args]); return { status: 'ok', space_id: 'demo' }; },
  readers: { conditions: { tab: '*', read: async context => {
    await assert.rejects(context.call('space_activity_summary', { space_ids: 'another' }), /scope mismatch/);
    const summary = await context.call('space_activity_summary', { window: '30d' });
    // #3156: the Activity reader's ledger page is fenced the same way.
    await assert.rejects(context.call('space_activity_operations', { space_ids: 'demo,another' }), /scope mismatch/);
    await context.call('space_activity_operations', { families: 'long_document' });
    return summary;
  } } } });
await controller.refresh(); const switching = controller.select('settings');
assert(snapshot.sections.conditions.data, 'common observations survive the tab read');
await switching;
assert.equal(transport.filter(c => c[0] === 'space_activity_summary').length, 2);
assert.deepEqual(transport[1], ['space_activity_summary', { window: '30d', space_ids: 'demo' }]);
assert.deepEqual(transport.filter(c => c[0] === 'space_activity_operations'), Array(2).fill(['space_activity_operations', { families: 'long_document', space_ids: 'demo' }]));
assert.equal(snapshot.sections.conditions.status, 'ready'); controller.dispose();

// #2157 live Overview: paced readers, the call budget of one open page, and "—" for every unmeasured value.
const live = await import('../../frontend/portal/src/shell/space-base/live-data.js');
{
  let clock = 0; const realNow = performance.now.bind(performance);
  performance.now = () => clock;
  const calls = []; let consolidated = '2026-11-09T10:00:00Z';
  const notes = [{ timestamp: '2026-11-09T10:00:00Z', agent: 'a', content: 'x', category: 'general' }];
  const reply = tool => ({
    space_info: { status: 'ok', space_id: 'demo', last_consolidation: consolidated, consolidation_count: 3 },
    live_read: { status: 'ok', space_id: 'demo', notes, has_more: false },
    space_summary: { status: 'ok', space_id: 'demo', synthesis_only: true, synthesis: 'Brief' },
  }[tool] || { status: 'ok', space_id: 'demo' });
  const makeReaders = () => ({ ...live.liveOverviewReaders(), overviewAlerts: { tab: '*', automaticIntervalMs: live.alertsPacing,
    read: async context => { await context.call('long_pending_list'); return context.call('long_ingest_list'); } } });
  const activityCalls = log => log.filter(c => c[1] === 'space_activity_summary').map(c => c[2]);
  const activityArgs = window => ({ window, families: 'short,consolidation', compare: false, space_ids: 'demo' });
  const assertActivityWindows = (log, label) => assert.deepEqual(
    activityCalls(log).sort((a, b) => a.window.localeCompare(b.window)),
    [activityArgs('1h'), activityArgs('24h')], label);
  const openOverview = (view, log, { legacy = false } = {}) => createSpaceController({
    mount: { ...mount, view }, spaceId: 'demo', identity, publish() {}, breadcrumb() {},
    route: { tab: 'overview' }, readers: makeReaders(),
    callTool: async (tool, args) => {
      log.push([clock, tool, args]);
      if (tool !== 'space_activity_summary') return reply(tool);
      if (legacy && args.window === '1h') return { status: 'error', code: 'invalid_argument' };
      return { status: 'ok', window: { name: args.window } };
    },
  });
  const budget = openOverview('live-budget', calls);
  await budget.refresh();
  assert.deepEqual(calls.map(c => c[1]).sort(), ['live_read', 'long_ingest_list', 'long_pending_list',
    'space_activity_summary', 'space_activity_summary', 'space_info', 'space_summary'], 'entry reads every section of the tab');
  assertActivityWindows(calls, 'entry reads both scoped activity windows exactly once');
  // Ten minutes of automatic ticks; one consolidation finishes at minute five.
  for (clock = live.LIVE_BUDGET.overviewTickMs; clock <= 10 * 60_000; clock += live.LIVE_BUDGET.overviewTickMs) {
    if (clock === 5 * 60_000) consolidated = '2026-11-09T10:05:00Z';
    await budget.refresh({ automatic: true });
  }
  // The shell's own health check reads system_health every 30 s.
  const HEALTH_PER_MINUTE = 2;
  let worst = 0;
  for (let start = 0; start + 60_000 <= 10 * 60_000; start += 1000) {
    worst = Math.max(worst, calls.filter(c => c[0] >= start && c[0] < start + 60_000).length + HEALTH_PER_MINUTE);
  }
  assert(worst <= 30, `one open Overview stays under 30 calls a minute (worst ${worst})`);
  const per = tool => calls.filter(c => c[1] === tool).length;
  assert.equal(per('space_info'), 101); assert.equal(per('live_read'), 101);
  assert.equal(per('space_summary'), 2, 'the synthesis is read again only after a consolidation finished');
  const windows = activityCalls(calls);
  const minuteReads = windows.filter(args => args.window === '1h').length;
  const dayReads = windows.filter(args => args.window === '24h').length;
  assert(minuteReads >= 20 && minuteReads <= 21, 'minute activity keeps the 30 s cadence');
  assert(dayReads >= 5 && dayReads <= 6, 'the 24 h read slows to the 120 s cadence');
  assert.equal(windows.length, minuteReads + dayReads);
  assert(per('long_pending_list') <= 11 && per('long_pending_list') >= 10);
  // An explicit refresh and a tab switch still read every section at once.
  calls.length = 0; await budget.refresh();
  assert.equal(per('space_summary'), 1); assert.equal(per('long_pending_list'), 1);
  assertActivityWindows(calls, 'explicit refresh reads both scoped activity windows exactly once');
  // Another tab keeps reading space conditions on every cycle.
  await budget.select('settings'); calls.length = 0;
  clock += 1000; await budget.refresh({ automatic: true });
  assert.equal(per('long_pending_list'), 1);
  clock += 1000; await budget.refresh({ automatic: true });
  assert.equal(per('long_pending_list'), 2);
  budget.dispose();
  // An older server refuses 1h once per mount, and keeps the 24h cadence.
  const legacyCalls = [];
  clock = 0;
  const legacy = openOverview('live-legacy-window', legacyCalls, { legacy: true });
  await legacy.refresh();
  assertActivityWindows(legacyCalls, 'entry probes the one-hour capability');
  legacyCalls.length = 0;
  for (clock = live.LIVE_BUDGET.overviewTickMs; clock <= 60_000; clock += live.LIVE_BUDGET.overviewTickMs) {
    await legacy.refresh({ automatic: true });
  }
  assert.deepEqual(activityCalls(legacyCalls), [activityArgs('24h'), activityArgs('24h')]);
  legacyCalls.length = 0;
  await legacy.refresh();
  assert.deepEqual(activityCalls(legacyCalls), [activityArgs('24h')], 'explicit refresh respects the refusal');
  legacy.dispose();
  // A failed refresh names its failed sections, so the live feed pauses only for the reads it depends on.
  const failing = createSpaceController({ mount: { ...mount, view: 'live-failure' }, spaceId: 'demo', identity, publish() {}, breadcrumb() {},
    route: { tab: 'overview' }, callTool: async tool => tool.startsWith('long_') ? { status: 'error' } : reply(tool), readers: makeReaders() });
  await assert.rejects(failing.refresh(), error => error.failed.includes('overviewAlerts') && !error.failed.includes('liveShort'));
  failing.dispose();
  // R1 (#2165): reads that fail from entry on are paced too. With the space and the feed healthy the poller never backs
  // off, so activity, synthesis and conditions must not retry on every tick.
  {
    const failedCalls = []; clock = 0;
    const broken = createSpaceController({ mount: { ...mount, view: 'live-broken' }, spaceId: 'demo', identity, publish() {}, breadcrumb() {},
      route: { tab: 'overview' }, readers: makeReaders(), callTool: async (tool, args) => { failedCalls.push([clock, tool, args]);
        return ['space_info', 'live_read'].includes(tool) ? reply(tool) : { status: 'error' }; } });
    await broken.refresh().catch(() => {});
    for (clock = live.LIVE_BUDGET.overviewTickMs; clock <= 10 * 60_000; clock += live.LIVE_BUDGET.overviewTickMs) {
      await broken.refresh({ automatic: true }).catch(() => {});
    }
    let worstFailing = 0;
    for (let start = 0; start + 60_000 <= 10 * 60_000; start += 1000) {
      worstFailing = Math.max(worstFailing, failedCalls.filter(c => c[0] >= start && c[0] < start + 60_000).length + HEALTH_PER_MINUTE);
    }
    assert(worstFailing <= 30, `failing reads keep one Overview under 30 calls a minute (worst ${worstFailing})`);
    const failedPer = tool => failedCalls.filter(c => c[1] === tool).length;
    for (const window of ['1h', '24h']) {
      assert(activityCalls(failedCalls).filter(args => args.window === window).length <= 21,
        'each failed activity window retries at its interval');
    }
    assert(failedPer('space_summary') <= 21, `synthesis retries at its interval (${failedPer('space_summary')})`);
    assert(failedPer('long_pending_list') <= 11, `conditions retry at their interval (${failedPer('long_pending_list')})`);
    broken.dispose();
  }
  // A paced reader is validated like every reader option.
  for (const bad of [{ tab: 'frame', automaticIntervalMs: 1000, read() {} }, { tab: '*', automaticIntervalMs: -1, read() {} },
    { tab: '*', automaticIntervalMs: 1000, backgroundIntervalMs: 1000, read() {} }, { tab: '*', automaticVersion: 'x', read() {} }]) {
    assert.throws(() => createSpaceController({ mount: { ...mount, view: 'bad' }, spaceId: 'demo', identity, publish() {}, breadcrumb() {},
      callTool: async () => ({}), readers: { bad } }));
  }
  performance.now = realNow;
}
{
  const hours = n => Array(24).fill(n);
  const value = { status: 'ok', window: { name: '24h' }, scope: { spaces_count: 1, denied_spaces: [] }, filters: { space_ids: ['demo'] },
    coverage: { complete: true, pending_records: 0, dropped_records: 0, families: { short: { complete: true }, consolidation: { complete: true } } },
    series: { short: hours(1), consolidation: hours(0) },
    families: { consolidation: { collected: true, executed: 0, tokens: { reported: 0 } } },
    consolidation_activity: { collected: true, buckets: hours({ tokens_reported: 0, notes_reported: 0 }) } };
  let parsed = live.liveActivity(value, 'demo');
  assert.equal(parsed.notesTotal, 24); assert.equal(parsed.consolidationsTotal, 0); assert.equal(parsed.tokens, 0, 'nothing ran and nothing reported is a measured zero');
  assert.equal(parsed.processedTotal, null, 'no reported hour is unknown, not zero'); assert(parsed.tokenSeries.every(n => n === null));
  // Incomplete coverage: a zero is unknown, a positive hour stays a lower bound.
  parsed = live.liveActivity({ ...value, status: 'partial', series: { short: hours(0), consolidation: hours(0) } }, 'demo');
  assert.equal(parsed.notesTotal, null); assert.equal(parsed.consolidationsTotal, null); assert.equal(parsed.tokens, null); assert.equal(parsed.complete, false);
  assert.equal(live.liveActivity({ ...value, window: { name: '1h' } }, 'demo'), null, 'only the 24-hour window this server knows');
  assert.equal(live.liveActivity(value, 'another'), null);
  parsed = live.liveActivity({ ...value, families: { consolidation: { collected: true, executed: 2, tokens: { reported: 2, prompt: 1000, completion: 200 } } } }, 'demo');
  assert.equal(parsed.tokens, 1200);
  parsed = live.liveActivity({ ...value, families: { consolidation: { collected: true, executed: 2, tokens: { reported: 1 } } } }, 'demo');
  assert.equal(parsed.tokens, null, 'unmeasured tokens are unknown');
  assert.equal(live.liveSpaceHash('demo'), '#/spaces/demo/live/tv'); assert.equal(live.liveSpaceComposition('supervisor'), null);
}
console.log('SV-OVERVIEW source, permission, receipt, dismissal and scoped controller guards passed');
