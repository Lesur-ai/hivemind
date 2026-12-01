// #1519 gap: the Space recovery module's own decisions on the real #1510
// controller. Server guards keep their own Python suites; the compiled
// browser journey owns dialogs, focus, download and navigation.
import assert from 'node:assert/strict';
import { createSpaceController } from '../../frontend/portal/src/shell/space-base/controller.js';
import { LOCAL_CALLER, localProfileHint } from './local_profile_hint.mjs';
// RECOVERY_MODULE lets the Python suite mutation-prove the shipped guards (#1874).
const { backupRows, bindTarget, canCreateBackup, canDeleteSpace, canDownload, canManageBackup, classify, createReceiptStore, permitted, recoveryActions, recoveryReaders, restorableInPlace }
  = await import(process.env.RECOVERY_MODULE || '../../frontend/portal/src/shell/space-base/recovery.js');

const LEGACY = Object.freeze({ backup_id: 'billing-api/2026-10-28T10-00-00', space_id: 'billing-api', timestamp: '2026-10-28T10-00-00', state: 'legacy' });
const COMPLETE = Object.freeze({ backup_id: `billing-api/full-${'a'.repeat(32)}`, space_id: 'billing-api', timestamp: '2026-10-30T09:00:00Z', state: 'complete' });
const DRAINING = Object.freeze({ backup_id: `billing-api/full-${'b'.repeat(32)}`, space_id: 'billing-api', timestamp: '2026-10-31T09:00:00Z', state: 'draining' });

function harness({ reply = async () => ({ status: 'ok' }), transfer = async () => new Blob(['x']), permissions = ['admin'], receipts } = {}) {
  const navigations = [], notices = [];
  const abort = new AbortController();
  let valid = true;
  const calls = [];
  const mount = { container: { isConnected: true }, spaceId: 'billing-api', view: 'space-detail',
    sessionGeneration: 5, epoch: 8, signal: abort.signal, isCurrent: () => valid };
  const controller = createSpaceController({ mount, spaceId: mount.spaceId, identity: () => ({ permissions }),
    readers: recoveryReaders, actions: recoveryActions({ receipts, notify: (...args) => notices.push(args), navigate: hash => navigations.push(hash), transfer: id => { calls.push(['transfer', id]); return transfer(id); } }),
    callTool: async (tool, args) => { calls.push([tool, args]); return reply(tool, args); },
    publish: () => {}, breadcrumb: () => {} });
  return { controller, calls, navigations, notices, target: row => bindTarget(controller.identity, row), invalidate() { valid = false; } };
}

export async function verifySpaceRecovery() {
// #2915: the caller of a local deployment (no permission entry) deletes a common space, as its profile
// admits; backups stay closed until its server offers them (#2914). Authenticated floors are unchanged.
{
  const previous = globalThis.toolCapabilityHint;
  globalThis.toolCapabilityHint = localProfileHint();
  try {
    assert.equal(canDeleteSpace(LOCAL_CALLER), true, 'a local caller deletes a common space');
    assert.equal(canCreateBackup(LOCAL_CALLER), false);
    assert.equal(canCreateBackup(LOCAL_CALLER, true), false);
    assert.equal(canManageBackup(LOCAL_CALLER), false);
    assert.equal(canDownload(LOCAL_CALLER), false, 'the Portal offers no local archive download yet (#2914 serves it to local programs)');
    const { caller_kind: _kind, ...unmarked } = LOCAL_CALLER;
    assert.equal(canDeleteSpace(unmarked), false, 'the same descriptor without the local caller kind is not a right');
    assert.equal(canDeleteSpace({ permissions: ['read', 'write'] }), false, 'an authenticated writer still cannot delete');
    assert.equal(canDeleteSpace({ permissions: ['read', 'write', 'manage'] }), true);
    assert.equal(canDeleteSpace({ auth_mode: 'browser', permissions: ['read', 'write', 'manage'] }), false);
    assert.equal(canDeleteSpace({ auth_mode: 'browser', permissions: [], operator_scope: 'deployment_operator' }), true);
  } finally { globalThis.toolCapabilityHint = previous; }
  assert.equal(canDeleteSpace(LOCAL_CALLER), false, 'without the page hint nothing is offered');
}
// #2118: a complete backup is offered to an admin token, or to a deployment operator holding write on
// this space (the server's own rule); Manage on a space alone is not operator authority.
const browser = (permissions, operator) => ({ auth_mode: 'browser', permissions, ...(operator ? { operator_scope: 'deployment_operator' } : {}) });
assert.equal(canCreateBackup({ permissions: ['admin'] }), true);
assert.equal(canCreateBackup({ permissions: ['read', 'write', 'manage'] }), false, 'a manage token is not an operator');
assert.equal(canCreateBackup(browser(['read', 'write'], true)), true, 'operator with write on the space');
assert.equal(canCreateBackup(browser(['read'], true)), false, 'operator without write on the space');
assert.equal(canCreateBackup(browser(['read', 'write', 'manage'], false)), false, 'space Manage without operator scope');
// Restore in place stays the historical-point restore: complete archives import into a new space.
assert.equal(restorableInPlace(LEGACY, false), true);
assert.equal(restorableInPlace(COMPLETE, false), false, 'a complete archive never restores in place');
assert.equal(restorableInPlace(LEGACY, true), false, 'a browser session needs the row action');
assert.equal(restorableInPlace({ ...LEGACY, browser_actions: { restore: true } }, true), true);
assert.equal(restorableInPlace({ ...COMPLETE, browser_actions: { restore: true } }, true), false);
// Exact success statuses only; a parsed non-success is refused, a lost answer unknown.
assert.equal(classify('restore', { status: 'ok' }).outcome, 'confirmed');
for (const status of ['accepted', 'warning', 'pending', 'restored', '']) assert.equal(classify('restore', { status }).outcome, 'refused', status);
assert.equal(classify('create', { status: 'accepted' }).outcome, 'confirmed');
assert.equal(classify('create', { status: 'ok' }).outcome, 'refused', 'create acceptance is accepted/created only');
assert.equal(classify('delete', { status: 'not_found', message: 'gone' }).message, 'gone');
for (const answer of [undefined, null, 'ok', { status: 'error', transport_unconfirmed: true }, { status: 'truncated' }]) {
  assert.equal(classify('space', answer).outcome, 'unknown');
}
assert.equal(classify('space', { status: 'partial', recovery_required: true, message: 'Payload deletion could not be confirmed.' }).outcome, 'partial');
assert.equal(classify('space', { status: 'partial' }).outcome, 'refused', 'partial without recovery_required is not a typed partial');
assert.equal(classify('space', { status: 'grants_cleaned', access_grants_removed: 2 }).outcome, 'partial', 'grants cleaned never means deleted');
assert.equal(classify('space', { status: 'read_only', message: "Not available with this token's permissions." }).outcome, 'refused');

// Rows of this space only; a prefix sibling or a mismatched space never appears.
const rows = backupRows({ backups: [LEGACY, { backup_id: 'billing-api-2/full-' + 'c'.repeat(32), space_id: 'billing-api-2' },
  { backup_id: 'other/x', space_id: 'billing-api' }, { backup_id: 'billing-api/2026-10-01T00-00-00' }, DRAINING, COMPLETE, null] }, 'billing-api');
assert.deepEqual(rows.map(row => row.backup_id), [DRAINING.backup_id, COMPLETE.backup_id, LEGACY.backup_id, 'billing-api/2026-10-01T00-00-00']);
assert.equal(rows[3].state, 'legacy', 'a point without state is a legacy point, never complete');
assert.deepEqual(backupRows({ status: 'error' }, 'billing-api'), []);

// Presentation floors of the existing pages.
assert.equal(permitted({ permissions: ['manage'] }, 'admin'), false);
assert.equal(permitted({ permissions: ['admin'] }, 'manage'), true);
assert.equal(permitted({ permissions: ['read'] }, 'read'), true);
assert.equal(permitted({}, 'read'), false);
assert.equal(canDownload({ permissions: ['read'] }), false);
assert.equal(canDownload({ permissions: ['read'], mode: 'managed' }), true);

// Resource-keyed calls stay inside the mounted space and carry no space_id.
{
  const h = harness();
  await h.controller.select('settings');
  assert.deepEqual(h.calls.map(([tool]) => tool), ['space_info', 'backup_list']);
  h.calls.length = 0;
  const ok = await h.controller.act('recoveryRestore', { target: h.target(LEGACY), row: LEGACY, confirmation: 'billing-api' });
  assert.equal(ok.outcome, 'confirmed');
  assert.deepEqual(h.calls, [['backup_restore', { confirm: true, backup_id: LEGACY.backup_id }]]);
  h.calls.length = 0;
  for (const id of ['other/2026', 'billing-api-x/2026', 'billing-api/', 'billing-api']) {
    const spoof = { ...LEGACY, backup_id: id };
    const result = await h.controller.act('recoveryDelete', { target: h.target(spoof), row: spoof, confirmation: 'billing-api' });
    assert.equal(result.outcome, 'blocked', `${id}: refused before transport`);
  }
  assert.deepEqual(h.calls, [], 'no cross-space resource request is sent');
}
// The controller seam refuses on its own, whatever a child module checks.
{
  const calls = [];
  const mount = { container: { isConnected: true }, spaceId: 'billing-api', view: 'space-detail', sessionGeneration: 1, epoch: 1,
    signal: new AbortController().signal, isCurrent: () => true };
  const controller = createSpaceController({ mount, spaceId: 'billing-api', identity: () => ({}), publish: () => {}, breadcrumb: () => {},
    callTool: async (tool, args) => { calls.push([tool, args]); return { status: 'ok' }; },
    actions: { raw: { run: async (ctx, [field, id, args]) => ctx.callResource('backup_delete', field, id, args).then(() => 'sent', error => error.message) } } });
  for (const input of [['backup_id', 'other/x', {}], ['backup_id', 'billing-api-x/1', {}], ['backup_id', 'billing-api/', {}],
    ['backup_id', 'billing-api/1', { space_id: 'billing-api' }], ['backup_id', 'billing-api/1', { backup_id: 'other/x' }], ['', 'billing-api/1', {}]]) {
    assert.equal(await controller.act('raw', input), 'Space scope mismatch', JSON.stringify(input));
  }
  assert.equal(await controller.act('raw', ['backup_id', 'billing-api/1', { confirm: true }]), 'sent');
  assert.deepEqual(calls, [['backup_delete', { confirm: true, backup_id: 'billing-api/1' }]]);
}

// Target binding, freshly listed row, eligibility and typed confirmation refuse locally.
{
  const h = harness();
  await h.controller.select('settings');
  h.calls.length = 0;
  const elsewhere = { ...h.target(LEGACY), epoch: 7 };
  const cases = [
    ['recoveryRestore', { target: elsewhere, row: LEGACY, confirmation: 'billing-api' }, /another space or session/],
    ['recoveryRestore', { target: h.target(LEGACY), row: null, confirmation: 'billing-api' }, /no longer listed/],
    ['recoveryRestore', { target: h.target(COMPLETE), row: COMPLETE, confirmation: 'billing-api' }, /state/],
    ['recoveryDelete', { target: h.target(DRAINING), row: DRAINING, confirmation: 'billing-api' }, /state/],
    ['recoveryDelete', { target: h.target(LEGACY), row: LEGACY, confirmation: 'billing-ap' }, /does not match/],
    ['recoveryDelete', { target: h.target(LEGACY), row: LEGACY }, /Type the space ID/],
    ['recoverySpaceDelete', { target: h.target(null), confirmation: 'BILLING-API' }, /does not match/],
    ['recoverySpaceDelete', { target: h.target(null) }, /Type the space ID/],
    ['recoveryDownload', { target: h.target(DRAINING), row: DRAINING }, /state/],
  ];
  for (const [name, input, message] of cases) {
    const result = await h.controller.act(name, input);
    assert.equal(result.outcome, 'blocked', name);
    assert.match(result.message, message);
  }
  assert.deepEqual(h.calls, [], 'a refused target sends nothing');
}

// A lost answer is unknown and is never repeated; a late answer is stale.
{
  let release;
  const h = harness({ reply: tool => tool === 'space_delete' ? Promise.reject(new TypeError('Failed to fetch'))
    : tool === 'backup_delete' ? new Promise(resolve => { release = resolve; }) : { status: 'ok' } });
  await h.controller.select('settings');
  h.calls.length = 0;
  const lost = await h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' });
  assert.equal(lost.outcome, 'unknown');
  assert.deepEqual(h.calls, [['space_delete', { confirm: true, space_id: 'billing-api' }]], 'exactly one request, no retry');
  const pending = h.controller.act('recoveryDelete', { target: h.target(LEGACY), row: LEGACY, confirmation: 'billing-api' });
  assert.deepEqual(await h.controller.act('recoveryDelete', { target: h.target(LEGACY), row: LEGACY, confirmation: 'billing-api' }),
    { status: 'unavailable' }, 'a duplicate submit is coalesced');
  h.invalidate();
  release({ status: 'deleted' });
  assert.equal((await pending).status, 'stale', 'an answer after the mount ends is discarded');
  assert.equal(h.calls.filter(([tool]) => tool === 'backup_delete').length, 1);
}

// Space deletion outcomes keep partial and grants-only results distinct.
for (const [answer, outcome] of [[{ status: 'deleted', files_deleted: 4, access_grants_removed: 1 }, 'confirmed'],
  [{ status: 'partial', recovery_required: true, files_total: 7, files_deleted: 3 }, 'partial'],
  [{ status: 'grants_cleaned', access_grants_removed: 2 }, 'partial'], [{ status: 'error', message: 'Shared state' }, 'refused']]) {
  const h = harness({ reply: tool => tool === 'space_delete' ? answer : { status: 'ok' } });
  await h.controller.select('settings');
  assert.equal((await h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' })).outcome, outcome);
  assert.deepEqual(h.navigations, outcome === 'confirmed' ? ['#/spaces'] : [], `${outcome}: navigation only after confirmed deletion`);
  assert.equal(h.notices.length, outcome === 'confirmed' ? 1 : 0);
}
{
  // A confirmed answer reaching an ended mount neither navigates nor notifies.
  let release;
  const h = harness({ reply: tool => tool === 'space_delete' ? new Promise(resolve => { release = resolve; }) : { status: 'ok' } });
  await h.controller.select('settings');
  const pending = h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' });
  h.invalidate(); release({ status: 'deleted' });
  await pending;
  assert.deepEqual(h.navigations, []); assert.deepEqual(h.notices, []);
}

// Create sends a complete capture; permissions gate the presentation only.
{
  const h = harness({ reply: tool => tool === 'backup_create' ? { status: 'accepted' } : { status: 'ok' }, permissions: ['manage'] });
  await h.controller.select('settings');
  assert.deepEqual(await h.controller.act('recoveryCreate', { target: h.target(null), description: 'x' }), { status: 'unavailable' });
  const admin = harness({ reply: tool => tool === 'backup_create' ? { status: 'accepted' } : { status: 'ok' } });
  await admin.controller.select('settings');
  admin.calls.length = 0;
  assert.equal((await admin.controller.act('recoveryCreate', { target: admin.target(null), description: `  ${'d'.repeat(1200)}` })).outcome, 'confirmed');
  assert.deepEqual(admin.calls, [['backup_create', { description: 'd'.repeat(1000), complete: true, space_id: 'billing-api' }]]);
}

// R1-F1: only a partial or unknown space deletion leaves a mount-bound receipt.
{
  const store = createReceiptStore();
  let seen = 0;
  store.subscribe(() => { seen++; });
  const target = bindTarget({ spaceId: 'billing-api', view: 'space-detail', sessionGeneration: 1, epoch: 1 });
  assert.equal(store.record(target, 'delete', classify('delete', { status: 'error' })), false);
  assert.equal(store.record(target, 'space', classify('space', { status: 'error', message: 'Shared state' })), false, 'a refusal changed nothing');
  assert.equal(store.record(target, 'space', classify('space', { status: 'deleted' })), false, 'confirmed deletion navigates instead');
  assert.equal(store.get(), null);
  assert.equal(store.record(target, 'space', classify('space', { status: 'partial', recovery_required: true })), true);
  assert.equal(store.get().view.outcome, 'partial');
  assert.equal(store.record(target, 'space', classify('space', undefined)), true);
  assert.equal(store.get().view.outcome, 'unknown');
  assert.equal(store.record(target, 'delete', classify('delete', undefined)), true, 'a lost backup deletion keeps a receipt');
  assert.equal(store.record(target, 'create', classify('create', undefined)), false, 'creation is not destructive');
  store.clear(); store.clear();
  assert.equal(store.get(), null); assert.equal(seen, 4);
}
// Sibling: restore and backup deletion keep an unknown receipt across a tab change too.
for (const [name, row, kind] of [['recoveryRestore', LEGACY, 'restore'], ['recoveryDelete', LEGACY, 'delete']]) {
  const receipts = createReceiptStore();
  let release;
  const h = harness({ receipts, reply: tool => tool.startsWith('backup_') && tool !== 'backup_list' ? new Promise(resolve => { release = resolve; }) : { status: 'ok' } });
  await h.controller.select('settings');
  const pending = h.controller.act(name, { target: h.target(row), row, confirmation: 'billing-api' });
  await h.controller.select('activity');
  release({ status: 'ok' });
  assert.equal((await pending).status, 'stale');
  assert.deepEqual([receipts.get()?.kind, receipts.get()?.view.outcome], [kind, 'unknown'], name);
}

// R2 (R1-F1 incomplete fix): the action, not the Settings component, records
// the receipt, so it survives a component removed before the answer arrives.
for (const [answer, outcome] of [[{ status: 'partial', recovery_required: true }, 'partial'], [Promise.reject(new TypeError('Failed to fetch')), 'unknown']]) {
  answer.catch?.(() => {});
  const receipts = createReceiptStore();
  let release;
  const h = harness({ receipts, reply: tool => tool === 'space_delete' ? new Promise(resolve => { release = () => resolve(answer); }) : { status: 'ok' } });
  await h.controller.select('settings');
  const pending = h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' });
  await h.controller.refresh({ automatic: true });
  assert.equal(receipts.get(), null);
  release();
  assert.equal((await pending).outcome, outcome);
  assert.equal(receipts.get()?.view.outcome, outcome, `${outcome}: recorded without any component`);
}
// R3: a tab change on the same mount aborts the transport, not the mount:
// the dispatched deletion leaves an unknown-outcome receipt, never nothing.
for (const answer of [{ status: 'partial', recovery_required: true }, Promise.reject(new TypeError('Failed to fetch'))]) {
  answer.catch?.(() => {});
  const receipts = createReceiptStore();
  let release;
  const h = harness({ receipts, reply: tool => tool === 'space_delete' ? new Promise(resolve => { release = () => resolve(answer); }) : { status: 'ok' } });
  await h.controller.select('settings');
  const pending = h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' });
  await h.controller.refresh({ automatic: true });
  await h.controller.select('activity');
  release();
  assert.equal((await pending).status, 'stale');
  assert.equal(receipts.get()?.view.outcome, 'unknown', 'tab change keeps an unknown-outcome receipt');
  assert.deepEqual(h.navigations, []);
}
{
  const receipts = createReceiptStore();
  let release;
  const h = harness({ receipts, reply: tool => tool === 'space_delete' ? new Promise(resolve => { release = resolve; }) : { status: 'ok' } });
  await h.controller.select('settings');
  const pending = h.controller.act('recoverySpaceDelete', { target: h.target(null), confirmation: 'billing-api' });
  h.invalidate();
  release({ status: 'partial', recovery_required: true });
  assert.equal((await pending).status, 'stale');
  assert.equal(receipts.get(), null, 'an ended mount records nothing');
}

// Download: failures and non-file answers are reported, never saved.
{
  const h = harness({ transfer: async () => { throw new Error('Transfer refused.'); } });
  await h.controller.select('settings');
  const failed = await h.controller.act('recoveryDownload', { target: h.target(COMPLETE), row: COMPLETE });
  assert.equal(failed.outcome, 'failed'); assert.match(failed.message, /Transfer refused\. Nothing was saved/);
  const odd = harness({ transfer: async () => ({ status: 'ok' }) });
  await odd.controller.select('settings');
  assert.equal((await odd.controller.act('recoveryDownload', { target: odd.target(COMPLETE), row: COMPLETE })).outcome, 'failed');
  const good = harness();
  await good.controller.select('settings');
  const saved = await good.controller.act('recoveryDownload', { target: good.target(COMPLETE), row: COMPLETE });
  assert.equal(saved.outcome, 'confirmed');
  assert.equal(saved.filename, `billing-api_full-${'a'.repeat(32)}.tar.gz`);
}
}
// Standalone execution (#1874 mutation proof); the legacy host suite also imports it.
if (process.argv[1] && import.meta.url === (await import('node:url')).pathToFileURL(process.argv[1]).href) {
  await verifySpaceRecovery();
  console.log('space recovery runtime: ok');
}
