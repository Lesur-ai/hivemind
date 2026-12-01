// #1518: the new inline transaction/context, plus access projection. #603's
// legacy-modal assertions remain unchanged and own their original controller.
import assert from 'node:assert/strict';
import { LOCAL_CALLER, localProfileHint } from './local_profile_hint.mjs';
const { canEditRules, canManagePolicy, canManageSettings, createRulesStore, settingsReaders, accessRows, ontologyActions, ontologyReader } = await import(process.env.SETTINGS_MODULE || '../../frontend/portal/src/shell/space-base/settings-data.js');
const identity = { spaceId: 'demo', view: 'space-detail', epoch: 4, sessionGeneration: 3 };
function harness(responses = {}) {
  const store = createRulesStore(), calls = [];
  let current = true, permissions = ['manage'], stored = 'base', caller = null;
  const ctx = { identity, signal: new AbortController().signal, isCurrent: () => current,
    call: async (tool, args) => { calls.push([tool, args]); if (responses[tool]) return responses[tool](args, calls);
      if (tool === 'space_rules') return { status: 'ok', rules: stored };
      if (tool === 'backup_create') return { status: 'created', backup_id: 'demo/backup' };
      if (tool === 'space_update_rules') { stored = args.rules; return { status: 'ok' }; }
      throw Error(tool);
    } };
  const session = () => caller ?? { permissions };
  store.open('base', identity); store.change({ draft: 'new', mode: 'changes' });
  return { store, calls, ctx, session, save: () => store.save(ctx, session), set current(value) { current = value; }, set permissions(value) { permissions = value; }, set caller(value) { caller = value; } };
}
// #2915: the caller of a local deployment edits the rules (its profile admits space_update_rules), with the
// same backup first; maintenance and the automatic policy keep their own floor. Authenticated floors unchanged.
{
 const previous = globalThis.toolCapabilityHint;
 globalThis.toolCapabilityHint = localProfileHint();
 try {
  const h = harness(); h.caller = LOCAL_CALLER; assert.equal((await h.save()).status, 'ok');
  assert.deepEqual(h.calls.map(c => c[0]), ['space_rules', 'backup_create', 'space_rules', 'space_update_rules']);
  assert.equal(canEditRules(LOCAL_CALLER), true);
  assert.equal(canManageSettings(LOCAL_CALLER), false, 'maintenance is not opened by the rules branch');
  // #2913 made space_auto_consolidation profile L: the threshold opens through the profile, never through the rules branch.
  assert.equal(canManagePolicy(LOCAL_CALLER), true);
  assert.equal(canManagePolicy({ permissions: ['read', 'write'] }), false, 'an authenticated writer still cannot set the policy');
  assert.equal(canManagePolicy({ permissions: ['manage'] }), true);
  assert.equal(canManagePolicy({ permissions: ['manage'], mode: 'read_only' }), false);
  assert.equal(canEditRules({ permissions: ['read', 'write'] }), false);
  assert.equal(canEditRules({ permissions: ['manage'], mode: 'read_only' }), false);
  const writer = harness(); writer.permissions = ['read', 'write'];
  assert.equal((await writer.save()).status, 'unavailable'); assert.equal(writer.calls.length, 0, 'an authenticated writer sends nothing');
 } finally { globalThis.toolCapabilityHint = previous; }
 const h = harness(); h.caller = LOCAL_CALLER;
 assert.equal((await h.save()).status, 'unavailable', 'without the page hint nothing is offered'); assert.equal(h.calls.length, 0);
 assert.equal(canManagePolicy(LOCAL_CALLER), false, 'nor the threshold');
}
{
 const h = harness(); assert.equal((await h.save()).status, 'ok');
 assert.deepEqual(h.calls.map(c => c[0]), ['space_rules', 'backup_create', 'space_rules', 'space_update_rules']);
 assert.equal(h.store.get().backupId, 'demo/backup'); assert.equal(h.store.get().draft, 'new');
}
for (const status of ['error', 'accepted', 'partial', 'queued']) {
 const h = harness({ backup_create: async () => ({ status, backup_id: 'demo/pending' }) });
 await h.save(); assert.equal(h.calls.some(c => c[0] === 'space_update_rules'), false, status); assert.match(h.store.get().error, /Backup failed/);
}
for (const result of [null, { status: 'created', backup_id: 'demo/b', transport_unconfirmed: true }, { status: 'created', backup_id: 'other/b' }]) {
 const h = harness({ backup_create: async () => result }); await h.save(); assert.equal(h.calls.length, 2); assert.equal(h.store.get().draft, 'new');
}
for (const afterBackup of [false, true]) {
 let reads = 0;
 const h = harness({ space_rules: async () => ({ status: 'ok', rules: ++reads === (afterBackup ? 2 : 1) ? 'concurrent' : 'base' }) });
 await h.save(); assert.equal(h.calls.some(c => c[0] === 'space_update_rules'), false); assert.equal(h.store.get().base, 'concurrent'); assert.equal(h.store.get().draft, 'new'); assert.match(h.store.get().notice, /stored rules changed/);
 if (afterBackup) assert.match(h.store.get().notice, /demo\/backup/);
}
{
 const h = harness(); h.store.change({ backup: false }); await h.save(); assert.deepEqual(h.calls.map(c => c[0]), ['space_rules', 'space_update_rules']);
}
for (const boundary of ['space_rules', 'backup_create']) {
 const h = harness({ [boundary]: async () => { h.current = false; return boundary === 'space_rules' ? { status: 'ok', rules: 'base' } : { status: 'created', backup_id: 'demo/b' }; } });
 await h.save(); assert.equal(h.calls.some(c => c[0] === 'space_update_rules'), false); assert.equal(h.store.get().draft, 'new');
}
{
 const h = harness({ backup_create: async () => { h.permissions = ['read']; return { status: 'created', backup_id: 'demo/b' }; } }); await h.save(); assert.equal(h.calls.some(c => c[0] === 'space_update_rules'), false);
}
for (const stored of ['base', 'new', 'someone else', null]) {
 let reads = 0;
 const h = harness({ space_update_rules: async () => ({ status: 'error', transport_unconfirmed: true }), space_rules: async () => ++reads < 3 ? { status: 'ok', rules: 'base' } : stored === null ? { status: 'error' } : { status: 'ok', rules: stored } });
 await h.save(); assert.equal(h.calls.at(-1)[0], 'space_rules'); assert.equal(h.store.get().draft, 'new');
 assert.match(h.store.get().error || h.store.get().notice, /demo\/backup/);
 assert.match(h.store.get().error || h.store.get().notice, stored === null ? /outcome unknown/ : stored === 'new' ? /now match/ : stored === 'base' ? /unchanged/ : /not to your draft/);
}
{
 let release;
 const h = harness({ backup_create: async () => new Promise(r => { release = r; }) });
 const flight = h.save(); await new Promise(r => setImmediate(r)); h.store.close(); assert.ok(h.store.get());
 await h.save(); assert.equal(h.calls.length, 2); release({ status: 'error' }); await flight; assert.equal(h.store.get().saving, false);
}
for (const draft of ['', ' ', 'base', 'a'.repeat(50001)]) { const h = harness(); h.store.change({ draft }); await h.save(); assert.equal(h.calls.length, 0); }
{
 const h = harness(); h.permissions = ['read']; await h.save(); assert.equal(h.calls.length, 0);
 h.permissions = ['manage']; h.store.open('base', { ...identity, epoch: 10 }); h.store.change({ draft: 'new', mode: 'changes' }); await h.save(); assert.equal(h.calls.length, 0);
}
const tokens = [
 { name: 'client', permissions: ['read'], space_ids: ['demo'], hash: 'SECRET', key: 'SECRET' },
 { name: 'unrelated', permissions: ['read'], space_ids: ['other'] },
 { name: 'revoked', permissions: ['admin'], revoked: true },
 { name: 'expired', permissions: ['admin'], expires_at: '2000-01-01' },
 { name: 'internal-long', permissions: ['admin'] },
 { name: 'admin', permissions: ['admin'] },
];
assert.deepEqual(accessRows({ status: 'ok', tokens }, 'demo').map(r => r.name), ['client', 'admin']);
assert.equal(JSON.stringify(accessRows({ status: 'ok', tokens }, 'demo')).includes('SECRET'), false);
assert.equal(accessRows({ status: 'error', tokens }, 'demo'), null);
{
 let calls = 0, admin = false;
 const readers = settingsReaders(() => ({ permissions: admin ? ['admin'] : ['read'] }), async () => { calls++; return { status: 'ok', tokens }; });
 const ctx = { identity, isCurrent: () => true };
 assert.equal((await readers.settingsAccess.read(ctx)).permitted, false); assert.equal(calls, 0);
 admin = true; const result = await readers.settingsAccess.read(ctx); assert.equal(calls, 1); assert.equal(result.rows.length, 2);
 const documentReader = ontologyReader('document'), vaultReader = ontologyReader('mid_archive');
 const pending = await documentReader.read({ call: async (_tool, args) => { assert.deepEqual(args, { scope: 'document' }); return { status: 'ok', scope: 'document', kind: 'automatic', state: 'pending', content: '' }; } });
 assert.equal(pending.state, 'pending');
 const archive = await vaultReader.read({ call: async (tool, args) => { assert.equal(tool, 'ontology_get'); assert.deepEqual(args, { scope: 'mid_archive' }); return { status: 'ok', scope: 'mid_archive', kind: 'automatic', state: 'ready', frozen: true, name: 'auto_vault', content: 'VAULT' }; } });
 assert.equal(archive.name, 'auto_vault'); assert.equal(archive.frozen, true);
 assert.equal((await vaultReader.read({ call: async () => ({ status: 'ok', scope: 'document', content: 'WRONG' }) })).status, 'unauthorized');
 assert.equal((await documentReader.read({ call: async () => ({ status: 'ok', scope: 'mid_archive', content: 'WRONG' }) })).status, 'unauthorized');
 const empty = await documentReader.read({ call: async () => ({ status: 'ok', scope: 'document',
   content: '', kind: 'automatic', state: 'pending', usage: 'empty', can_change: true, selection_etag: 'a'.repeat(64) }) });
 assert.equal(empty.usage, 'empty'); assert.equal(empty.canChange, true); assert.equal(empty.selectionEtag, 'a'.repeat(64));
 const actions = ontologyActions(() => ({ permissions: ['manage'] })), changes = [];
 const change = { identity, call: async (tool, args) => { changes.push([tool, args]); return { status: 'ok', scope: args.scope, space_id: identity.spaceId }; } };
 assert.equal(actions.chooseOntology.allowed(), true);
 assert.equal(ontologyActions(() => ({ permissions: ['read'] })).chooseOntology.allowed(), false);
 assert.equal((await actions.chooseOntology.run(change, { scope: 'document', ontology: 'auto', expectedSelection: empty.selectionEtag })).status, 'ok');
 assert.deepEqual(changes, [['long_ontology_set', { scope: 'document', ontology: 'auto', expected_selection: 'a'.repeat(64) }]]);
 assert.equal((await actions.chooseOntology.run(change, { scope: 'other', ontology: 'auto', expectedSelection: empty.selectionEtag })).status, 'error');
 assert.equal(changes.length, 1);
 assert.equal((await actions.chooseOntology.run({ identity, call: async () => ({ status: 'ok', scope: 'mid_archive', space_id: identity.spaceId }) },
   { scope: 'document', ontology: 'auto', expectedSelection: empty.selectionEtag })).status, 'error');
}
{
 const { maintenanceActions, maintenanceMessage } = await import(process.env.MAINTENANCE_MODULE || '../../frontend/portal/src/shell/space-base/maintenance.js');
 let permissions = ['manage'], current = true, info = { status: 'ok', space_id: identity.spaceId };
 const actions = maintenanceActions(() => ({ auth_mode: 'browser', permissions }));
 const calls = [], ctx = { identity, isCurrent: () => current, call: async (name, args) => {
   calls.push([name, args]);
   return name === 'space_info' ? info : { status: 'ok' };
 } };
 for (const name of ['settingsCheckSize', 'maintenanceCompact', 'maintenanceRepairScan', 'maintenanceRepair', 'maintenanceTrash', 'maintenanceRestore']) {
   assert.equal(actions[name].allowed(), true); await actions[name].run(ctx, { entryId: 'original' });
 }
 assert.deepEqual(calls, [['bank_compact', { dry_run: true }], ['space_info', undefined], ['bank_compact', { dry_run: false }],
   ['bank_repair', { dry_run: true }], ['bank_repair', { dry_run: false }], ['short_trash_list', { limit: 50 }], ['short_trash_restore', { entry_ids: 'original' }]]);
 permissions = ['read']; assert.equal(actions.maintenanceRestore.allowed(), false);
 await actions.maintenanceRestore.run(ctx, { entryId: 'original' }); assert.equal(calls.length, 7);
 permissions = ['manage']; current = false;
 await actions.maintenanceCompact.run(ctx); assert.equal(calls.length, 7);
 current = true;
 info = { status: 'ok', space_id: 'other' };
 assert.equal((await actions.maintenanceCompact.run(ctx)).status, 'refused');
 assert.deepEqual(calls.slice(7), [['space_info', undefined]]);
 assert.match(maintenanceMessage({ code: 'access_denied' }), /permission/);
 assert.match(maintenanceMessage({ code: 'auth17_commit_unqualified' }), /unavailable on this deployment/);
}
// #1874: orphan SHORT note collection moved from the retired operator page into
// Settings › Maintenance. The legacy admin_gc_runtime oracles are kept here on
// the new owner: exact opaque proof, every invalidation boundary, one mutation,
// typed results, and lost answers that are unknown rather than retry-safe.
{
 const m = await import(process.env.MAINTENANCE_MODULE || '../../frontend/portal/src/shell/space-base/maintenance.js');
 const tick = () => new Promise(resolve => setImmediate(resolve));
 // A refused gesture settles at once; a sent one stays pending until its answer.
 const settled = promise => Promise.race([promise, tick().then(() => ({ kind: 'pending' }))]);
 const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
 const space = (overrides = {}) => Object.freeze({ spaceId: 'alpha', view: 'space-detail', sessionGeneration: 51, epoch: 9, ...overrides });
 function gcHarness(identity = space()) {
   const calls = [], pending = [];
   const h = { identity, current: true, mounted: true, calls, pending, store: m.createGcStore() };
   h.ctx = () => ({ identity: h.identity, isCurrent: () => h.current, isMounted: () => h.mounted,
     call(tool, args) { calls.push({ tool, args }); const d = deferred(); pending.push(d); return d.promise; } });
   return h;
 }
 const dry = ({ count = 2, token = 'opaque-proof-A', age = 7, message = 'scan <b>A</b>' } = {}) => ({ status: 'ok', max_age_days: age,
   cutoff_date: '2026-07-06T00:00:00+00:00', total_old_notes: count, total_old_size: 42, eligible_set_token: token, message,
   spaces: { alpha: { total_notes: count + 1, old_notes: count, old_notes_size: 42, by_agent: { orphan: count }, oldest: '20260101T000000', keys_count: count } } });
 // A native store proposal: no age echo, the mode and age are bound inside its token.
 const native = ({ count = 2, token = 'native-proof-A', mode = 'dry-run' } = {}) => ({ status: 'ok', mode, total_old_notes: count, eligible_set_token: token,
   proposal_id: 'proposal-1', selected_sources: Array.from({ length: count }, (_, i) => ({ key: `alpha/short/n${i}.md`, content_sha256: 'a'.repeat(64), kind: i ? 'unclaimed' : 'note', author: i ? null : 'orphan' })) });
 async function proven(h, response = dry(), mode = 'consolidate') {
   h.store.setMode(mode);
   const scan = h.store.scan(h.ctx()); await tick(); h.pending.at(-1).resolve(response); await scan; return h.store.proofFor(h.identity);
 }

 // Exact proof bound to the chosen action plus mount identity; the token is carried unread and sent once.
 {
  const h = gcHarness();
  assert.equal(h.store.get().mode, 'consolidate', 'consolidation is the default action');
  const proof = await proven(h, dry({ token: 'opaque-equal-count-proof' }), 'delete');
  assert.deepEqual(h.calls[0], { tool: 'admin_gc_notes', args: { max_age_days: 7, confirm: false, delete_only: true } });
  assert.deepEqual(Object.keys(proof).sort(), ['count', 'epoch', 'maxAgeDays', 'mode', 'sessionGeneration', 'spaceId', 'token', 'view']);
  assert.equal(proof.mode, 'delete');
  assert.equal(m.gcChallenge(proof), 'delete 2 notes');
  assert.equal(h.store.get().scan.data.message, 'scan <b>A</b>', 'the server message is kept verbatim for a text slot');
  assert.deepEqual(m.gcScanRows(h.store.get().scan.data), [{ id: 'alpha', old: '2', total: '3', size: '42 B', oldest: '20260101T000000', keys: '2', agents: [['orphan', '2']] }]);
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked', 'a deletion check never authorizes a consolidation');
  assert.equal(h.store.proofFor(h.identity), null, 'a refused mismatched gesture drops the proof');
  await proven(h, dry({ token: 'opaque-equal-count-proof' }), 'delete');
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 1 notes'))).kind, 'blocked');
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 2 notes '))).kind, 'blocked');
  assert.equal(h.calls.length, 2, 'a wrong challenge never reaches the server');
  const removal = h.store.remove(h.ctx(), 'delete 2 notes'); await tick();
  assert.deepEqual(h.calls[2].args, { max_age_days: 7, confirm: true, delete_only: true, expected_eligible_set_token: 'opaque-equal-count-proof' });
  assert.equal(h.store.proofFor(h.identity), null, 'a mutation consumes the proof');
  assert.equal(h.store.get().busy, 'delete');
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 2 notes'))).kind, 'blocked');
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked', 'one GC mutation at a time');
  assert.equal((await settled(h.store.scan(h.ctx()))).kind, 'blocked', 'no check while a mutation runs');
  assert.equal(h.calls.length, 3);
  h.pending[2].resolve({ status: 'deleted', deleted: 2, delete_requested: 2, delete_failed: 0, message: 'supprimées <script>bad()</script>' });
  const receipt = await removal;
  assert.equal(receipt.kind, 'success'); assert.equal(receipt.title, 'Deletion complete');
  assert.equal(receipt.message, 'supprimées <script>bad()</script>');
  assert.equal(h.store.get().receipt, receipt); assert.equal(h.store.get().busy, null);
  await tick(); assert.equal(h.calls.length, 3, 'delete never rescans or retries by itself');
 }
 // Consolidation needs its own check, sends its token and reports partial per-agent details as partial.
 {
  const h = gcHarness();
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked', 'no consolidation without a check'); assert.equal(h.calls.length, 0);
  const proof = await proven(h, dry({ token: 'consolidation-proof' }));
  assert.deepEqual(h.calls[0].args, { max_age_days: 7, confirm: false, delete_only: false });
  assert.equal(proof.mode, 'consolidate');
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 2 notes'))).kind, 'blocked', 'a consolidation check never authorizes a deletion');
  await proven(h, dry({ token: 'consolidation-proof' }));
  const run = h.store.consolidate(h.ctx()); await tick();
  assert.deepEqual(h.calls.at(-1).args, { max_age_days: 7, confirm: true, delete_only: false, expected_eligible_set_token: 'consolidation-proof' });
  h.pending.at(-1).resolve({ status: 'partial', reason: 'partial_consolidation', consolidated: 1, consolidation_requested: 2, consolidation_failed: 1,
    consolidation_details: { alpha: { orphan: { status: 'partial', reason: 'incomplete_consolidation', notes_processed: 1, notes_requested: 2, message: 'détail <unsafe>' } } },
    message: 'consolidation <partielle>' });
  const receipt = await run;
  assert.equal(receipt.kind, 'partial'); assert.equal(receipt.title, 'Consolidation partial');
  assert.match(receipt.summary, /1 of 2 old notes consolidated; 1 not consolidated/);
  assert.deepEqual(receipt.details, [{ space: 'alpha', agent: 'orphan', status: 'partial', processed: '1/2', reason: 'incomplete_consolidation', message: 'détail <unsafe>' }]);
  assert.equal(h.calls.length, 3);
 }
 // The native store proposal arms a proof without an age echo and lists its sources without content.
 {
  const h = gcHarness();
  const proof = await proven(h, native({ count: 3 }), 'delete');
  assert.equal(proof.token, 'native-proof-A'); assert.equal(proof.count, 3); assert.equal(proof.mode, 'delete');
  assert.deepEqual(m.gcSelectedSources(h.store.get().scan.data), { total: 3, unattributed: 2, keys: ['alpha/short/n0.md', 'alpha/short/n1.md', 'alpha/short/n2.md'] });
  assert.equal(m.gcSelectedSources({ selected_sources: Array.from({ length: 25 }, (_, i) => ({ key: `k${i}`, kind: 'note' })) }).keys.length, 20);
  assert.deepEqual(m.gcSelectedSources({ selected_sources: [null, { key: 3 }, { key: 'x', kind: 'note' }] }), { total: 1, unattributed: 0, keys: ['x'] });
  const removal = h.store.remove(h.ctx(), 'delete 3 notes'); await tick();
  assert.deepEqual(h.calls[1].args, { max_age_days: 7, confirm: true, delete_only: true, expected_eligible_set_token: 'native-proof-A' });
  h.pending[1].resolve({ job_id: 'job-42', kind: 'gc', status: 'queued', state: 'queued', error: null });
  const queued = await removal;
  assert.equal(queued.kind, 'queued'); assert.equal(queued.title, 'Deletion queued'); assert.match(queued.summary, /job-42/); assert.match(queued.summary, /not resent|Nothing is resent/);
  assert.equal(h.store.proofFor(h.identity), null, 'a queued job leaves no proof behind');
 }
 // Native and legacy results: queued, busy, partial, conflict and refusals are never success.
 {
  const conflict = m.gcReceipt('delete', { status: 'conflict', reason: 'eligible_set_changed', deleted: 0, message: 'ensemble remplacé' });
  assert.equal(conflict.kind, 'conflict'); assert.equal(conflict.title, 'The old notes changed'); assert.equal(conflict.reason, 'eligible_set_changed');
  assert.equal(m.gcReceipt('consolidate', { status: 'conflict', reason: 'gc_reviewed_set_changed' }).title, 'The old notes changed');
  const partial = m.gcReceipt('delete', { status: 'partial', reason: 'partial_delete', delete_requested: 2, deleted: 1, delete_failed: 1 });
  assert.equal(partial.kind, 'partial'); assert.match(partial.summary, /1 of 2 old notes deleted; 1 not deleted/);
  assert.equal(m.gcReceipt('delete', { status: 'ok' }).kind, 'refused', 'consolidation success is not deletion success');
  assert.equal(m.gcReceipt('consolidate', { status: 'deleted' }).kind, 'refused');
  for (const reason of ['eligible_set_token_required', 'eligible_set_confirmation_required', 'eligible_set_proposal_required']) {
    assert.equal(m.gcReceipt('delete', { status: 'error', reason }).title, 'A fresh check is required', reason);
  }
  const busy = m.gcReceipt('consolidate', { status: 'waiting', reason: 'lane_busy' });
  assert.equal(busy.kind, 'conflict'); assert.match(busy.summary, /Nothing was queued/);
  const failed = m.gcReceipt('delete', { job_id: 'job-9', kind: 'gc', status: 'dead_letter', error: 'gc_failed' });
  assert.equal(failed.kind, 'refused'); assert.match(failed.summary, /job-9 failed \(gc_failed\)/);
  assert.equal(m.gcReceipt('delete', { job_id: 'job-9', kind: 'consolidation', status: 'queued' }).kind, 'refused', 'only a GC job is a GC receipt');
  assert.equal(m.gcReceipt('delete', { status: 'ok', mode: 'delete_only', deleted_note_keys: ['a', 'b'] }).kind, 'success');
  assert.equal(m.gcReceipt('delete', { status: 'ok', mode: 'consolidate', deleted_note_keys: ['a'] }).kind, 'refused', 'a native consolidation is not a deletion');
  assert.equal(m.gcReceipt('consolidate', { status: 'ok', mode: 'delete_only', deleted_note_keys: ['a'] }).kind, 'refused', 'a native deletion is not a consolidation');
  const consolidated = m.gcReceipt('consolidate', { status: 'ok', mode: 'consolidate', deleted_note_keys: ['a', 'b'] });
  assert.equal(consolidated.kind, 'success'); assert.match(consolidated.summary, /2 old notes consolidated/);
  const nativePartial = m.gcReceipt('consolidate', { status: 'partial', reason: 'gc_partial', deleted_note_keys: ['a'] });
  assert.equal(nativePartial.kind, 'partial'); assert.match(nativePartial.summary, /1 old notes were consolidated before the cleanup stopped/);
  for (const lost of [undefined, null, 'text', { status: 'deleted', transport_unconfirmed: true }]) {
    const receipt = m.gcReceipt('delete', lost);
    assert.equal(receipt.kind, 'unknown'); assert.match(receipt.summary, /may or may not have been applied/); assert.match(receipt.summary, /not resent automatically/);
  }
 }
 // Age or action edits, a new check, another space, mount epoch or session revoke the proof.
 {
  const h = gcHarness();
  await proven(h, dry(), 'delete');
  h.store.setAge('8'); assert.equal(h.store.proofFor(h.identity), null);
  h.store.setAge('7'); assert.equal(h.store.proofFor(h.identity), null, 'A->B->A of the age never resurrects a proof');
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 2 notes'))).kind, 'blocked');
  await proven(h, dry(), 'delete');
  h.store.setMode('consolidate'); assert.equal(h.store.proofFor(h.identity), null, 'changing the action revokes the proof');
  h.store.setMode('delete'); assert.equal(h.store.proofFor(h.identity), null, 'A->B->A of the action never resurrects a proof');
  h.store.setMode('bogus'); assert.equal(h.store.get().mode, 'delete', 'unknown actions are ignored');
  await proven(h, dry(), 'delete');
  for (const other of [space({ spaceId: 'beta' }), space({ epoch: 10 }), space({ sessionGeneration: 52 }), space({ view: 'other' }), null]) {
    assert.equal(h.store.proofFor(other), null, JSON.stringify(other));
  }
  const fresh = h.store.scan(h.ctx());
  assert.equal(h.store.proofFor(h.identity), null, 'starting a check revokes the prior proof before I/O');
  await tick(); h.pending.at(-1).resolve({ status: 'error', reason: 'route_refused', message: 'refusée' }); await fresh;
  assert.equal(h.store.proofFor(h.identity), null, 'a refused check never restores the earlier proof');
  for (const bad of [{ ...dry(), max_age_days: 8 }, { ...dry(), eligible_set_token: '' }, { ...dry(), total_old_notes: -1 }, { ...dry(), total_old_notes: 1.5 },
    { ...native(), eligible_set_token: undefined }, { ...native(), status: 'error' }]) {
    assert.equal(await proven(h, bad, 'delete'), null, JSON.stringify(bad));
  }
 }
 // Reordered checks: only the newest answer can authorize; a late check after a mutation started is dropped.
 {
  const h = gcHarness();
  const older = h.store.scan(h.ctx()); await tick(); const olderCall = h.pending.at(-1);
  const newer = h.store.scan(h.ctx()); await tick(); h.pending.at(-1).resolve(dry({ token: 'newer-proof', message: 'newer' })); await newer;
  olderCall.resolve(dry({ token: 'older-proof', message: 'older' })); await older;
  assert.equal(h.store.proofFor(h.identity).token, 'newer-proof'); assert.equal(h.store.get().scan.data.message, 'newer');
  const late = h.store.scan(h.ctx()); await tick(); const lateCall = h.pending.at(-1);
  // A scan in flight already revoked the proof: re-arm one, then start a mutation before the late answer.
  lateCall.resolve(dry({ token: 'armed-proof' })); await late;
  const later = h.store.scan(h.ctx()); await tick(); const laterCall = h.pending.at(-1);
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked', 'a check in flight leaves nothing to confirm');
  await proven(h, dry({ token: 'mutation-proof' }));
  const run = h.store.consolidate(h.ctx()); await tick();
  laterCall.resolve(dry({ token: 'late-proof' })); await later;
  assert.equal(h.store.proofFor(h.identity), null, 'a check answered after a mutation started cannot arm a cleanup');
  h.pending.at(-1).resolve({ status: 'ok', consolidated: 2 }); await run;
  assert.equal(h.store.proofFor(h.identity), null);
  // Even once that mutation has finished, a check sent before it never authorizes.
  await proven(h, dry({ token: 'second-proof' }));
  const before = h.store.scan(h.ctx()); await tick(); const beforeCall = h.pending.at(-1);
  await proven(h, dry({ token: 'third-proof' }));
  const second = h.store.consolidate(h.ctx()); await tick(); h.pending.at(-1).resolve({ status: 'ok', consolidated: 0 }); await second;
  beforeCall.resolve(dry({ token: 'pre-mutation-proof' })); await before;
  assert.equal(h.store.proofFor(h.identity), null, 'a pre-mutation check answered afterwards is dropped');
 }
 // A previous session's proof is never usable, and a stale check is dropped.
 {
  const h = gcHarness(space({ sessionGeneration: 51 }));
  await proven(h, dry(), 'delete');
  h.identity = space({ sessionGeneration: 52 });
  assert.equal((await settled(h.store.remove(h.ctx(), 'delete 2 notes'))).kind, 'blocked'); assert.equal(h.calls.length, 1);
  const scan = h.store.scan(h.ctx()); await tick(); h.current = false; h.pending.at(-1).resolve(dry()); await scan;
  assert.equal(h.store.proofFor(h.identity), null); assert.equal(h.store.get().scan, null);
 }
 // Invalid thresholds never reach the server.
 for (const raw of ['-1', '1.5', '', ' ', '7d', '9007199254740993']) {
  const h = gcHarness();
  h.store.setAge(raw);
  assert.equal(m.gcAge(raw), null, raw);
  assert.equal((await h.store.scan(h.ctx())).status, 'invalid'); assert.equal(h.store.get().scan.status, 'invalid');
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked');
  assert.equal(h.calls.length, 0, `invalid threshold ${JSON.stringify(raw)} reached the server`);
 }
 assert.equal(m.gcAge(' 0 '), 0);
 // Not sent when the view moved; a lost or aborted answer is unknown and kept for this mount only.
 {
  const h = gcHarness();
  await proven(h);
  h.current = false;
  assert.equal((await settled(h.store.consolidate(h.ctx()))).kind, 'blocked'); assert.equal(h.calls.length, 1);
  h.current = true;
  const run = h.store.consolidate(h.ctx()); await tick(); h.current = false; h.pending.at(-1).reject(new Error('aborted by a tab change'));
  const receipt = await run;
  assert.equal(receipt.kind, 'unknown'); assert.equal(h.store.get().receipt, receipt, 'the mount keeps the unknown outcome across tabs');
  assert.equal(h.calls.length, 2, 'never resent');
  const gone = gcHarness(); await proven(gone);
  const lost = gone.store.consolidate(gone.ctx()); await tick(); gone.mounted = false; gone.current = false; gone.pending.at(-1).resolve({ status: 'ok' });
  await lost; assert.equal(gone.store.get().receipt, null);
 }
 // Presentation floor mirrors the server exposure: an admin token or a managed operator
 // credential. The server refuses every signed-in browser session, operators included.
 assert.equal(m.canCollectGarbage({ permissions: ['admin'] }), true);
 assert.equal(m.canCollectGarbage({ permissions: ['manage'] }), false);
 assert.equal(m.canCollectGarbage({ permissions: ['admin'], mode: 'read_only' }), false);
 assert.equal(m.canCollectGarbage({ permissions: ['admin'], caller_kind: 'local_declared' }), false);
 assert.equal(m.canCollectGarbage({ auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['read'] }), false);
 assert.equal(m.canCollectGarbage({ auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['admin', 'manage'] }), false);
 assert.equal(m.canCollectGarbage({ auth_mode: 'browser', permissions: ['admin', 'manage'] }), false);
 assert.equal(m.gcUnavailableToSession({ auth_mode: 'browser', permissions: ['manage'] }), true);
 assert.equal(m.gcUnavailableToSession({ permissions: ['admin'] }), false);
 assert.equal(m.canCollectGarbage(null), false);
 {
  let identity = { permissions: ['manage'] };
  const gc = m.createGcStore(), actions = m.maintenanceActions(() => identity, gc);
  assert.equal(actions.maintenanceGcScan.allowed(), false); assert.equal(actions.maintenanceGcDelete.allowed(), false);
  const calls = []; const ctx = { identity: space(), isCurrent: () => true, call: async (...args) => { calls.push(args); return dry(); } };
  assert.equal((await actions.maintenanceGcScan.run(ctx)).code, 'access_denied'); assert.equal(calls.length, 0);
  identity = { auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['admin', 'manage'] };
  assert.equal(actions.maintenanceGcScan.allowed(), false);
  assert.equal((await actions.maintenanceGcScan.run(ctx)).code, 'access_denied', 'a browser session never sends a request the server refuses'); assert.equal(calls.length, 0);
  identity = { permissions: ['admin', 'manage'] }; assert.equal(actions.maintenanceGcScan.allowed(), true);
  await actions.maintenanceGcScan.run(ctx); assert.equal(calls.length, 1); assert.equal(gc.proofFor(space()).token, 'opaque-proof-A');
  assert.equal(m.maintenanceActions(() => identity).maintenanceGcScan, undefined, 'no GC action without its store');
 }
 // Compaction receipts: sizes never fabricated, recovery facts typed, target diagnostics content-free.
 {
  assert.equal(m.knownBytes(null), 'Unknown'); assert.equal(m.knownBytes(0), '0 B'); assert.equal(m.knownBytes(-1), 'Unknown'); assert.equal(m.knownBytes('12'), 'Unknown');
  const recovery = { status: 'partial', recovery_required: true, failure_reason: 'compaction_apply_recovery_unverified', failed_phase: 'apply', rollback_outcome: 'unverified',
    apply_may_have_mutated: true, total_size_after: null, files_applied_before_failure: 1, preimage_id: 'alpha/pre',
    failures: [{ filename: 'facts.md', error: 'compaction_apply_failed' }], files: [{ filename: 'facts.md', error: 'compaction_apply_failed', source_sha256: 'c'.repeat(64) }],
    remediation: 'Inspect the retained preimage before manual recovery.', message: 'recovery <server-message>' };
  const failure = m.compactionFailure(recovery);
  assert.equal(failure.title, 'Compaction recovery required'); assert.equal(failure.recovery, true); assert.equal(failure.mutated, true);
  assert.equal(failure.finalSize, null, 'a null post size is unknown, never 0');
  assert.deepEqual([failure.reason, failure.phase, failure.rollback, failure.appliedBeforeFailure, failure.remediation],
    ['compaction_apply_recovery_unverified', 'apply', 'unverified', 1, 'Inspect the retained preimage before manual recovery.']);
  assert.deepEqual(failure.files, [{ filename: 'facts.md', error: 'compaction_apply_failed', target: '' }], 'duplicate failure rows are merged');
  // A malformed diagnostic never blanks the recovery state; it is shown as text (React escapes it).
  const keys = { failure_reason: 'reason', failed_phase: 'phase', rollback_outcome: 'rollback', remediation: 'remediation' };
  for (const field of ['status', 'failure_reason', 'failed_phase', 'rollback_outcome', 'remediation']) for (const [value, text] of [[7, '7'], [true, 'true'], [['<v>', 2], '<v>, 2']]) {
    const malformed = m.compactionFailure({ ...recovery, [field]: value });
    assert.equal(malformed.title, 'Compaction recovery required', field); assert.equal(malformed.mutated, true); assert.equal(malformed.finalSize, null);
    if (keys[field]) assert.equal(malformed[keys[field]], text, field);
  }
  assert.equal(m.compactionFailure({ status: 7 }).title, 'Compaction refused or failed (7)');
  assert.deepEqual(m.compactionFiles({ status: 'partial', files: [{ filename: 23, error: ['<file-error>'] }] }).map(row => [row.filename, row.failure]), [['23', '<file-error>']]);
  assert.equal(m.compactionFailure({ status: 'conflict' }).title, 'Consolidation in progress');
  assert.equal(m.compactionFailure({ status: 'error', total_size_after: 10 }).finalSize, '10 B');
  const target = { filename: 'facts.md', error: 'ambiguous_or_missing_compaction_target', operation_index: 2, target_resolution: 'missing', target_match_count: 0,
    target_heading_sha256: 'e'.repeat(64), heading: 'UI_RAW_COMPLETION_HEADING_SECRET_4f27' };
  const diagnostic = m.compactionFailure({ status: 'error', failures: [target] }).files[0].target;
  assert.equal(diagnostic, `operation_index=2; target_resolution=missing; target_match_count=0; target_heading_sha256=${'e'.repeat(64)}`);
  for (const broken of [{ target_match_count: 1 }, { target_resolution: 'ambiguous', target_match_count: 1 }, { target_heading_sha256: 'E'.repeat(64) }, { operation_index: -1 }, { error: 'other' }]) {
    assert.equal(m.safeTargetDetail({ ...target, ...broken }), '', JSON.stringify(broken));
  }
  const files = m.compactionFiles({ status: 'ok', dry_run: false, files: [{ filename: 'facts.md', size: 400, max_size: 100, over_limit: true, compacted_size: 60, reduction_pct: 85, source_sha256: 'a'.repeat(64), result_sha256: 'b'.repeat(64) },
    { filename: 'small.md', size: 10, max_size: 100, over_limit: false }, { filename: 'gone.md', over_limit: true }] });
  assert.deepEqual(files.map(row => [row.filename, row.size, row.after, row.outcome]), [['facts.md', '400 B', '60 B', 'Reduced 85%'], ['small.md', '10 B', 'Unknown', 'Within the limit'], ['gone.md', 'Unknown', 'Unknown', 'Result unavailable']]);
  assert.equal(files[0].result, 'b'.repeat(64));
  assert.equal(m.compactionFiles({ status: 'ok', dry_run: true, files: [{ filename: 'x.md', over_limit: true }] })[0].outcome, 'Over the limit');
 }
}
console.log('space settings runtime: ok');

// #1927 / #1948: one space-bound focus request. #2121: Settings reads and focuses no ontology;
// each definition is read by its contextual view (long/index.jsx).
{
 const { createSectionFocus } = await import(process.env.SETTINGS_MODULE || '../../frontend/portal/src/shell/space-base/settings-data.js');
 const focus = createSectionFocus(), readers = settingsReaders(() => ({}), async () => ({}));
 assert.deepEqual(Object.keys(readers).sort(), ['settingsAccess', 'settingsRules']);
 for (const section of ['ontology', 'vault-ontology']) { focus.request(section, 'demo'); assert.equal(focus.get(), null, section); }
 focus.request('access', 'demo'); const first = focus.get();
 assert.equal(first.section, 'access'); assert.equal(first.spaceId, 'demo');
 focus.request('backups', 'other'); const next = focus.get();
 focus.done(first); assert.equal(focus.get(), next, 'an old focus cannot consume the new space request');
 assert.equal(next.spaceId, 'other'); assert.equal(next.section, 'backups'); assert.equal(next.seq, first.seq + 1);
 focus.done(next); assert.equal(focus.get(), null);
 focus.request('maintenance', 'demo'); assert.equal(focus.get().section, 'maintenance');
 focus.request(null, 'other'); assert.equal(focus.get(), null);
}
