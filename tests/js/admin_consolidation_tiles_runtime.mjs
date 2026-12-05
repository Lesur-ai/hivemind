// #779 per-note consolidation tiles: pure derivation from one job payload.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const consolidationPath = process.argv[2];
assert.ok(consolidationPath, 'consolidation view path is required');

const escapeHtml = value => String(value ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
const stub = kind => o => `<div class="state-${kind}">${escapeHtml((o && o.title) || o || '')}</div>`;

function load() {
    const ctx = {
        console, esc: escapeHtml, icon: () => '', panel: h => `<section>${h}</section>`,
        serverMessage: m => `<p>${escapeHtml(m)}</p>`, statusDot: (s, t) => `<span>${escapeHtml(t)}</span>`,
        renderTimestamp: v => `<time>${escapeHtml(v)}</time>`, copyable: v => `<code>${escapeHtml(v)}</code>`,
        monoBlock: v => `<pre>${escapeHtml(v)}</pre>`, renderAutoCompaction: () => '',
        stateError: stub('error'), stateEmpty: stub('empty'), stateLoading: stub('loading'), stateUnavailable: stub('unavailable'),
        registerAction() {}, AdminViews: { register() {} }, AdminRouter: { epoch: 1 },
        document: { getElementById: () => null },
        // #1198: the React document's owner flag; the legacy document has none.
        HivemindLegacyHost: { consolidationView: { external: () => ctx.owned === true } },
    };
    vm.createContext(ctx);
    const source = fs.readFileSync(consolidationPath, 'utf8');
    const instrumented = source.replace("AdminViews.register('consolidation', render);",
        'globalThis.__tiles = { tileModel, progressTiles, jobRow, renderJob, tilesView, jobView };');
    assert.notEqual(instrumented, source, 'instrumentation anchor missing');
    vm.runInContext(instrumented, ctx, { filename: consolidationPath });
    return ctx;
}

const ctx = load();
const { tileModel, progressTiles, jobRow, renderJob, tilesView, jobView } = ctx.__tiles;
let seq = 0;
const job = (status, progress, extra = {}) => ({ job_id: `consol_${++seq}`, space_id: 'billing', status, progress, ...extra });
const states = model => model.states.join(',');
const tilesIn = html => (html.match(/class="consol-tile consol-tile-[a-z]+" title=/g) || []).length;

// Running: the whole active lot shares "processing"; earlier lots done, later waiting.
{
    const j = job('running', { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 2 });
    const m = tileModel(j);
    assert.equal(m.available, true);
    assert.equal(states(m), 'done,done,done,active,active,active,pending,pending');
    const html = progressTiles(j);
    assert.equal(tilesIn(html), 8, 'one tile per selected note');
    assert.match(html, /3\/8<\/span> notes processed/);
    assert.match(html, /Batch 2 of 3/);
    assert.match(html, /role="img" aria-label="Per-note progress as of last refresh: 8 notes in 3 batches of up to 3, 3 consolidated, 3 processing in batch 2, 2 waiting\."/);
    assert.equal(/%/.test(html), false, 'no invented percentage');
    assert.equal(/tabindex|<button/.test(html), false, 'tiles are not interactive targets');
    // A later read of the same job advances whole lots only.
    const later = { ...j, progress: { ...j.progress, notes_done: 6, batches_done: 2, current_batch: 3 } };
    assert.equal(states(tileModel(later)), 'done,done,done,done,done,done,active,active');
    // Retry wait keeps the same lot active and says so.
    assert.match(progressTiles({ ...j, progress: { ...j.progress, phase: 'batch_retry_wait' } }), /Batch 2 of 3 · waiting to retry/);
    // Between lots (planned / batch_done) no lot is processing.
    assert.equal(states(tileModel({ ...j, progress: { ...j.progress, phase: 'batch_done', current_batch: 1 } })), 'done,done,done,pending,pending,pending,pending,pending');
}

// New SHORT notes never move tiles: a later payload for the same job with another
// selection size fails closed instead of reflowing; other jobs are independent.
{
    const j = job('running', { phase: 'planned', batch_size: 2, notes_total: 4, notes_done: 0, batches_total: 2, batches_done: 0, current_batch: 0 });
    assert.equal(tileModel(j).total, 4);
    const grown = { ...j, progress: { ...j.progress, notes_total: 6, batches_total: 3 } };
    assert.deepEqual({ ...tileModel(grown) }, { available: false, reason: 'selection_changed' });
    assert.match(progressTiles(grown), /selection changed/);
    assert.equal(tilesIn(progressTiles(grown)), 0);
    const other = { ...grown, job_id: 'consol_other' };
    assert.equal(tileModel(other).total, 6, 'a different job keeps its own selection');
    const sameIdOtherSpace = { ...grown, space_id: 'design' };
    assert.equal(tileModel(sameIdOtherSpace).total, 6, 'pins are scoped by space');
    assert.equal(tileModel(j).total, 4, 'the original job is unchanged');
}

// Queued: notes are selected when the worker starts — never invented tiles.
{
    const q = job('queued', { phase: 'queued', batch_size: 3, notes_total: null, notes_done: 0, batches_total: null, batches_done: 0, current_batch: 0 });
    const html = progressTiles(q);
    assert.equal(tilesIn(html), 0);
    assert.match(html, /Notes are selected when the job starts\./);
    assert.match(jobRow(q), /Notes are selected when the job starts/);
}

// Inconsistent or partial counters fail closed with an explicit state.
for (const progress of [
    { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 2, batches_total: 3, batches_done: 1, current_batch: 2 },
    { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 3 },
    { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 4, batches_done: 1, current_batch: 2 },
    { phase: 'batch_running', batch_size: 0, notes_total: 8, notes_done: 0, batches_total: 0, batches_done: 0, current_batch: 1 },
    { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 9, batches_total: 3, batches_done: 4, current_batch: 2 },
    { phase: 'batch_running', batch_size: 3, notes_total: 8.5, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 2 },
    { phase: 'batch_running', notes_total: 8, notes_done: 3 },
]) {
    const html = progressTiles(job('running', progress));
    assert.equal(tilesIn(html), 0, `fails closed: ${JSON.stringify(progress)}`);
    assert.match(html, /Per-note progress unavailable/);
}
assert.match(progressTiles(job('running', { phase: 'batch_running' })), /Per-note progress unavailable for this job/);
assert.match(progressTiles(job('running', { phase: 'planned', batch_size: 3, notes_total: 1001, notes_done: 0, batches_total: 334, batches_done: 0 })), /Too many notes to draw.*0\/1001 notes processed/);
assert.match(progressTiles(job('succeeded', { phase: 'done', batch_size: 3, notes_total: 0, notes_done: 0, batches_total: 0, batches_done: 0 })), /No notes were selected/);

// Terminal success: every tile consolidated; source cleanup is a separate line.
{
    const s = job('succeeded', { phase: 'done', batch_size: 3, notes_total: 7, notes_done: 7, batches_total: 3, batches_done: 3, current_batch: 3 },
        { result: { status: 'ok', notes_total: 7, notes_processed: 7, notes_deleted: 7, notes_delete_failed: 0, batches_total: 3, batches_completed: 3 } });
    assert.equal(states(tileModel(s)), 'done,done,done,done,done,done,done');
    const html = renderJob(s);
    assert.equal(tilesIn(html), 7, 'inspector draws the terminal grid');
    assert.match(html, /3 of 3 batches completed/);
    assert.match(html, /Source notes removed from SHORT after confirmation: 7 of 7\./);
    assert.equal(html.includes('Processing'), false, 'no processing legend after completion');
}

// Terminal failure: completed lots consolidated, failing lot red, rest not
// processed; sources are reported as kept, never as deleted by the error.
{
    const f = job('failed', { phase: 'failed', batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 1 },
        { error: 'Consolidation failed.', result: { status: 'partial', failed_batch: 2, notes_total: 8, notes_processed: 3, notes_deleted: 3, notes_delete_failed: 0, batches_total: 3, batches_completed: 1 } });
    assert.equal(states(tileModel(f)), 'done,done,done,error,error,error,pending,pending');
    const html = renderJob(f);
    assert.match(html, /3 in failed batch 2, 2 not processed/);
    assert.match(html, /Source notes removed from SHORT after confirmation: 3 of 8 · 5 kept in SHORT\./);
    assert.match(html, /<li><span class="consol-tile consol-tile-error" aria-hidden="true"><\/span>Error<\/li>/);
    assert.match(html, /Not processed<\/li>/);
    // No identifiable failing lot: nothing is painted red.
    const unknown = { ...f, result: { ...f.result, failed_batch: undefined } };
    assert.equal(states(tileModel(unknown)), 'done,done,done,pending,pending,pending,pending,pending');
    // A failing lot that contradicts completed lots fails closed.
    assert.equal(tileModel({ ...f, result: { ...f.result, failed_batch: 1 } }).available, false);
}

// Completed prefix not finalized: bank applied, nothing acknowledged — tiles
// say "not confirmed", never "consolidated".
{
    const u = job('failed', { phase: 'failed', batch_size: 2, notes_total: 4, notes_done: 0, batches_total: 2, batches_done: 1, current_batch: 1 },
        { result: { status: 'partial', failure_reason: 'metadata_update_failed', notes_total: 4, notes_processed: 0, notes_deleted: 0, notes_delete_failed: 2, batches_total: 2, batches_completed: 1 } });
    assert.equal(states(tileModel(u)), 'unconfirmed,unconfirmed,pending,pending');
    const html = renderJob(u);
    assert.match(html, /0 consolidated, 2 not confirmed, 2 not processed/);
    assert.match(html, /0 of 4 · 4 kept in SHORT · 2 could not be removed/);
    const missingCleanup = { ...u, result: { status: 'partial' } };
    assert.match(renderJob(missingCleanup), /Source cleanup was not reported\./);
}

// R1-F1: cancellation and crash keep intermediate progress but their terminal
// result has no confirmation counters (consolidation_queue.py handlers). A
// completed batch is then "not confirmed", never "consolidated".
{
    const intermediate = { batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 2, current_batch_notes: 3 };
    const cancelled = job('failed', { ...intermediate, phase: 'failed' }, { error: 'Consolidation was cancelled; bank recovery may be incomplete.',
        result: { status: 'partial', message: 'Consolidation was cancelled; bank recovery may be incomplete.', failure_reason: 'consolidation_cancelled' } });
    const crashed = job('failed', { ...intermediate, phase: 'failed', retry_reason: null }, { error: 'Consolidation failed unexpectedly before producing a result.',
        result: { status: 'error', message: 'Consolidation failed unexpectedly before producing a result.', failure_reason: 'consolidation_crashed' } });
    for (const failed of [cancelled, crashed]) {
        const m = tileModel(failed);
        assert.equal(states(m), 'unconfirmed,unconfirmed,unconfirmed,pending,pending,pending,pending,pending', failed.result.failure_reason);
        const html = renderJob(failed);
        assert.match(html, /0\/8<\/span> notes processed/);
        assert.match(html, /0 consolidated, 3 not confirmed, 5 not processed/);
        assert.match(html, /1 of 3 batches written before the stop, not confirmed/);
        assert.equal(html.includes('batches completed'), false);
        assert.match(html, /Source cleanup was not reported\./);
        assert.equal(/consol-tile-done" title/.test(html), false, 'no confirmed tile without terminal evidence');
    }
    // Terminal counters that contradict the reported progress fail closed.
    const contradicted = job('succeeded', { phase: 'done', batch_size: 3, notes_total: 8, notes_done: 8, batches_total: 3, batches_done: 3 },
        { result: { status: 'ok', notes_total: 8, notes_processed: 5, batches_completed: 3, notes_deleted: 5 } });
    assert.equal(tileModel(contradicted).available, false);
    assert.match(progressTiles(contradicted), /counters are inconsistent/);
}

// R2 (R1-F1 incomplete fix): above the drawing cutoff the text fallback uses the
// same terminal confirmation, so cancellation/crash never report processed notes.
{
    const big = { batch_size: 3, notes_total: 1002, notes_done: 3, batches_total: 334, batches_done: 1, current_batch: 2 };
    const cancelled = job('failed', { ...big, phase: 'failed' }, { result: { status: 'partial', failure_reason: 'consolidation_cancelled' } });
    const crashed = job('failed', { ...big, phase: 'failed' }, { result: { status: 'error', failure_reason: 'consolidation_crashed' } });
    for (const failed of [cancelled, crashed]) {
        const html = renderJob(failed);
        assert.match(html, /Too many notes to draw; see the counters\. 0\/1002 notes processed\./, failed.result.failure_reason);
        assert.equal(html.includes('3/1002'), false, 'no unconfirmed progress count');
        assert.match(html, /Source cleanup was not reported\./);
    }
    const contradicted = job('failed', { ...big, phase: 'failed' }, { result: { status: 'partial', notes_processed: 5, batches_completed: 1 } });
    assert.match(progressTiles(contradicted), /counters are inconsistent/);
    const done = job('succeeded', { ...big, phase: 'done', notes_done: 1002, batches_done: 334, current_batch: 334 },
        { result: { status: 'ok', notes_processed: 1002, batches_completed: 334, notes_deleted: 1002, notes_delete_failed: 0 } });
    const html = renderJob(done);
    assert.match(html, /1002\/1002 notes processed\./);
    assert.match(html, /Source notes removed from SHORT after confirmation: 1002 of 1002\./);
    assert.equal(tilesIn(html), 0);
    // A running large job still reports its live completed-lot count.
    assert.match(progressTiles(job('running', { ...big, phase: 'batch_running' })), /3\/1002 notes processed\./);
}

// Manual compaction keeps its own indeterminate bar; no tiles.
{
    const c = job('running', { phase: 'compacting' }, { kind: 'manual_compaction' });
    const html = progressTiles(c);
    assert.match(html, /consol-bar-indeterminate/);
    assert.equal(tilesIn(html), 0);
}

// Hostile payload values never reach the markup unescaped.
{
    const x = job('running', { phase: '<img src=x onerror=alert(1)>', batch_size: 1, notes_total: 1, notes_done: 0, batches_total: 1, batches_done: 0 });
    x.job_id = '"><script>';
    const html = progressTiles(x) + jobRow(x);
    assert.equal(/<img|<script/.test(html), false);
}

// React consumes the same display-ready models directly; markup remains usable.
{
    const model = value => JSON.parse(JSON.stringify(value));
    const running = job('running', { phase: 'batch_running', batch_size: 3, notes_total: 8, notes_done: 3, batches_total: 3, batches_done: 1, current_batch: 2 });
    const failed = job('failed', { phase: 'failed', batch_size: 9, notes_total: 31, notes_done: 9, batches_total: 4, batches_done: 1, current_batch: 1 },
        { error: 'boom', result: { status: 'partial', failed_batch: 2, notes_total: 31, notes_processed: 9, notes_deleted: 9, notes_delete_failed: 0, batches_total: 4, batches_completed: 1 } });
    const legacyHtml = progressTiles(running);
    ctx.owned = true;
    assert.doesNotMatch(progressTiles(running), /consol-host/, 'the stable markup API never returns an unrendered placeholder');
    assert.match(progressTiles(running), /consol-tile-grid/, 'the stable markup API remains usable');
    // The tiles carry the legacy texts and states, run-length encoded in drawing order.
    const tiles = { view: model(tilesView(running)) };
    assert.deepEqual(tiles.view.runs, [['done', 3], ['active', 3], ['pending', 2]]);
    assert.equal(tiles.view.lotLabel, 'Batch 2 of 3');
    assert.ok(legacyHtml.includes(escapeHtml(`Per-note progress as of last refresh: ${tiles.view.summary}.`)), 'same summary as the legacy label');
    assert.deepEqual(tiles.view.legend.map(([state]) => state), ['done', 'active', 'pending']);
    // Terminal jobs keep the cleanup line, the failed lot and the terminal legend.
    const terminal = model(tilesView(failed));
    assert.deepEqual(terminal.runs, [['done', 9], ['error', 9], ['pending', 13]]);
    assert.equal(terminal.sources, 'Source notes removed from SHORT after confirmation: 9 of 31 · 22 kept in SHORT.');
    assert.equal(terminal.pendingLabel, 'Not processed');
    // Unavailable states stay text; the text fallback keeps its counters and cleanup line.
    assert.match(model(tilesView(job('queued', { phase: 'queued' }))).text, /selected when the job starts/);
    const big = { batch_size: 3, notes_total: 1002, notes_done: 3, batches_total: 334, batches_done: 1, current_batch: 2 };
    const bigFailed = model(tilesView(job('failed', { ...big, phase: 'failed' }, { result: { status: 'partial' } })));
    assert.equal(bigFailed.type, 'unavailable');
    assert.equal(bigFailed.counters, '0/1002 notes processed.');
    assert.equal(bigFailed.sources, 'Source cleanup was not reported.');
    // Manual compaction keeps a bar; a payload without progress draws nothing.
    const bar = model(tilesView(job('running', { phase: 'compacting' }, { kind: 'manual_compaction' })));
    assert.deepEqual([bar.type, bar.pct], ['bar', null]);
    assert.equal(progressTiles(job('running', null, { kind: 'manual_compaction' })), '');
    assert.equal(tilesView(job('running', null, { kind: 'manual_compaction' })), null);
    // The inspector body: identity, stamps, rows and the failed outcome.
    const view = model(jobView({ ...failed, scope_label: 'All agents', requested_by: 'qa', requested_at: '2026-10-11T08:00:00Z',
        result: { ...failed.result, bank_size_advisory: [{ filename: 'a.md', utf8_bytes: 5, max_size: 3 }, { filename: 7 }],
            auto_compaction: { status: 'partial', recovery_required: true, files: [{ filename: 'a.md', over_limit: true, error: 'x' }, { filename: 'b.md', over_limit: false }] } } }));
    assert.deepEqual([view.status, view.space_id, view.scope_label, view.requested_by, view.error], ['failed', 'billing', 'All agents', 'qa', 'boom']);
    assert.deepEqual(view.stamps, [['Started at', ''], ['Last activity', '2026-10-11T08:00:00Z']]);
    assert.ok(view.result.rows.some(([k, v]) => k === 'Failed batch' && v === '2'));
    assert.equal(view.result.partial, 'Partial completion: 1 of 4 batches.');
    assert.deepEqual(view.advisory, [{ filename: 'a.md', utf8_bytes: 5, max_size: 3 }]);
    assert.deepEqual(view.auto.files, [{ filename: 'a.md', error: 'x' }]);
    assert.equal(view.tiles.type, 'tiles');
    assert.deepEqual(model(jobView({ status: 'not_found', message: 'Job unavailable' })), {
        notFound: true, status: 'not_found', message: 'Job unavailable',
    });
    assert.deepEqual(model(jobView(null)), { empty: true });
    // A finished manual compaction has no tiles; a hostile value stays data, never markup.
    const compacted = model(jobView({ job_id: '"><script>', space_id: 'billing', kind: 'manual_compaction', status: 'succeeded', progress: { phase: 'done' }, result: { files_total: 2 } }));
    assert.equal(compacted.tiles, null);
    assert.equal(compacted.job_id, '"><script>');
    const unknownGuarantee = renderJob(job('succeeded', null, { kind: 'manual_compaction', guarantee: 'future<guarantee>' }));
    assert.match(unknownGuarantee, /<code>future&lt;guarantee&gt;<\/code>/);
    assert.doesNotMatch(unknownGuarantee, /<guarantee>|does not survive a restart/);
    ctx.owned = false;
    assert.equal(progressTiles(running), legacyHtml, 'the legacy document keeps its markup');
}

// #3101: a failed run that completed no batch is not partial, and the stop cause
// comes only from the closed `diagnostic` (top level, then result.diagnostic).
{
    const model = value => JSON.parse(JSON.stringify(value));
    const quota = { cause: 'provider_quota_exhausted', category: 'permanent', phase: 'generation',
        acquired: { notes: 0, batches: 0 }, remaining: { notes: 5, batches: 1 } };
    const stopped = 'Consolidation stopped at batch 1/1 (batch_llm_failed) before changing any live bank file, note, or metadata.';
    // The QA 1.7.0 RC2 job shape.
    const rc2 = job('failed', { phase: 'failed', batch_size: 5, notes_total: 5, notes_done: 0, batches_total: 1, batches_done: 0, current_batch: 1 },
        { error: stopped, diagnostic: quota, result: { status: 'error', failure_reason: 'batch_llm_failed', failed_batch: 1,
            notes_total: 5, notes_processed: 0, notes_remaining: 5, batches_total: 1, batches_completed: 0 } });
    const quotaLabel = 'The AI provider refused the request: the account quota is used up.';
    const row = jobRow(rc2);
    assert.doesNotMatch(row, /Partial completion/, 'no batch completed: not partial');
    assert.match(row, /Stop cause/);
    assert.ok(row.includes(quotaLabel), 'plain-language cause in the row');
    assert.match(row, /<code>provider_quota_exhausted<\/code>/, 'exact code in the row');
    const view = model(jobView(rc2));
    assert.equal(view.result.partial, '', 'no partial line in Details');
    assert.deepEqual(view.cause, { code: 'provider_quota_exhausted', label: quotaLabel });
    const details = renderJob(rc2);
    assert.doesNotMatch(details, /Partial completion/);
    assert.ok(details.includes(quotaLabel) && details.includes('<code>provider_quota_exhausted</code>'));
    // A batch acquired in the diagnostic alone, out of more than one, is partial.
    const acquired = { ...rc2, diagnostic: { ...quota, acquired: { notes: 2, batches: 1 }, remaining: { notes: 3, batches: 1 } },
        result: { ...rc2.result, batches_total: 2, batches_completed: undefined } };
    assert.match(jobRow(acquired), /Partial completion/);
    assert.equal(model(jobView(acquired)).result.partial, 'Partial completion: 1 of 2 batches.');
    // Every batch completed: not partial.
    const complete = { ...rc2, result: { ...rc2.result, batches_total: 2, batches_completed: 2 } };
    assert.doesNotMatch(jobRow(complete), /Partial completion/);
    // The result's own diagnostic is read when the job has none; the top level wins.
    const nested = { ...rc2, diagnostic: undefined, result: { ...rc2.result, diagnostic: { ...quota, cause: 'provider_timeout', category: 'transient' } } };
    assert.deepEqual(model(jobView(nested)).cause, { code: 'provider_timeout', label: 'The AI provider did not answer in time.' });
    assert.equal(model(jobView({ ...nested, diagnostic: quota })).cause.code, 'provider_quota_exhausted');
    // An unknown code is shown as the code; no diagnostic, no cause line.
    const future = { ...rc2, diagnostic: { ...quota, cause: 'future_cause' } };
    assert.deepEqual(model(jobView(future)).cause, { code: 'future_cause', label: 'future_cause' });
    assert.match(jobRow(future), /Stop cause: <code>future_cause<\/code>/);
    const bare = { ...rc2, diagnostic: undefined };
    assert.equal(model(jobView(bare)).cause, null);
    assert.doesNotMatch(jobRow(bare) + renderJob(bare), /Stop cause/);
    // Only the closed cause code is read: never error, message or any other field.
    const leaky = { ...rc2, error: 'quota exceeded for key sk-123', message: 'provider said <x>',
        diagnostic: { cause: 'provider says: key sk-123 <b>', phase: 'generation', detail: 'sk-123' } };
    assert.equal(model(jobView(leaky)).cause, null, 'a cause that is not a closed code is not shown');
    assert.doesNotMatch(jobRow({ ...leaky, error: '' }), /sk-123|Stop cause/);
    assert.equal(model(jobView({ ...bare, error: 'provider_quota_exhausted' })).cause, null, 'error text is never a cause');
}

console.log('admin consolidation tiles runtime: ok');
