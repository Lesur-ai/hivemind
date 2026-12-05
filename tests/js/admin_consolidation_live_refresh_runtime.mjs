import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const consolidationPath = process.argv[2];
assert.ok(consolidationPath, 'consolidation view path is required');

const escapeHtml = value => String(value ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
const stateStub = kind => options => {
    const o = typeof options === 'string' ? { title: options } : (options || {});
    return `<div class="state-${kind}">${escapeHtml(o.title || '')}</div>`;
};

function fakeElement() { return { innerHTML: '', isConnected: true, contains: () => false, querySelector: () => null, querySelectorAll: () => [], classList: { contains: () => true } }; }

function harness(enabled = true, host = null) {
    const timers = [];            // scheduled callbacks: {id, fn, ms, cancelled}
    const calls = [];             // callTool invocations: {name, args}
    const modal = { style: { display: 'none' }, shows: [] };
    let nextResponse = () => ({});
    const actions = {}, listeners = {};
    let generation = 1;
    // #2163: since #804 the shared scheduler reads a view only once its Date.now()
    // deadline is reached, so firing a fake timer advances this clock by the
    // timer's delay, as elapsed browser time would.
    let clockOffset = 0;
    class HarnessDate extends Date {
        constructor(...args) { super(...(args.length ? args : [Date.now() + clockOffset])); }
        static now() { return Date.now() + clockOffset; }
    }
    const elements = { consolJobFreshness: fakeElement(), consolFreshness: fakeElement(), consolPickerActions: fakeElement(), consolPickSpace: { value: '' }, consolStaleResults: fakeElement(), consolStaleMinNotes: { value: '5' }, consolStaleMinAge: { value: '5' }, consolLanes: fakeElement(), consolSubtitle: fakeElement(), consolStale: fakeElement(), adminModal: modal };
    const ctx = {
        console,
        Date: HarnessDate,
        esc: escapeHtml,
        icon: () => '',
        panel: html => `<section>${html}</section>`,
        pageHeader: (t, a) => `<header>${escapeHtml(t)}${a}</header>`,
        serverMessage: m => `<p>${escapeHtml(m)}</p>`,
        statusDot: (s, t) => `<span>${escapeHtml(t)}</span>`,
        dataTable: (h, rows) => `<table>${Array.isArray(rows) ? rows.join('') : String(rows ?? '')}</table>`,
        renderTimestamp: v => `<time>${escapeHtml(v)}</time>`,
        copyable: v => `<code>${escapeHtml(v)}</code>`,
        monoBlock: v => `<pre>${escapeHtml(v)}</pre>`,
        truncateMiddle: v => String(v ?? ''),
        stateError: stateStub('error'), stateEmpty: stateStub('empty'),
        stateLoading: stateStub('loading'), stateUnavailable: stateStub('unavailable'),
        registerAction(name, fn) { actions[name] = fn; }, showToast() {}, showDestructiveModal() {},
        currentSessionGeneration: () => generation, sessionGenerationIsCurrent: g => g === generation,
        showModal(title, body, confirmLabel, onConfirm) { if (elements.consolJobSnapshot) elements.consolJobSnapshot.isConnected = false; elements.consolJobSnapshot = fakeElement(); modal.style.display = 'flex'; modal.shows.push(String(body)); modal.confirm = onConfirm; },
        closeModal() { modal.style.display = 'none'; },
        openConsolidationLauncher(options) { modal.shows.push(JSON.stringify(options.spaces)); },
        callTool: async (name, args) => { calls.push({ name, args }); return nextResponse(name, args); },
        AdminViews: { register() {} },
        AdminRouter: { epoch: 1, go() {}, refresh() {}, current: () => ({}) },
        document: {
            hidden: false,
            addEventListener(name, fn) { listeners[name] = fn; },
            dispatchEvent() {},
            querySelector() { return null; },
            querySelectorAll() { return []; },
            getElementById(id) { return elements[id] || null; },
        },
        window: {},
        CustomEvent: function(name) { this.type = name; },
        localStorage: { getItem: () => JSON.stringify({ enabled, intervalSeconds: 15 }), setItem() {} },
        setTimeout(fn, ms) { const id = timers.length + 1; timers.push({ id, fn, ms, cancelled: false }); return id; },
        clearTimeout(id) { const t = timers.find(x => x.id === id); if (t) t.cancelled = true; },
    };
    // #1198: the React document's owner of the Consolidation screen.
    if (host) ctx.HivemindLegacyHost = { consolidationView: host };
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync(new URL('../../src/live_mem/static/js/admin/portal-refresh.js', import.meta.url), 'utf8') + '\nglobalThis.__refresh = PortalRefresh;', ctx);
    ctx.__refresh.beginSession();
    // Load the actual shared renderer, as the browser shell does. Keep this
    // seam present even in fixtures with no automatic-maintenance outcome.
    const appSource = fs.readFileSync(new URL('../../src/live_mem/static/js/admin/legacy-host.js', import.meta.url), 'utf8');
    const helperStart = appSource.indexOf('function renderAutoCompaction(');
    const helperEnd = appSource.indexOf('\nfunction ', helperStart + 1);
    assert.ok(helperStart >= 0 && helperEnd > helperStart, 'shared maintenance renderer is missing');
    vm.runInContext(appSource.slice(helperStart, helperEnd), ctx);

    const source = fs.readFileSync(consolidationPath, 'utf8');
    const instrumented = source.replace(
        "AdminViews.register('consolidation', render);",
        'globalThis.__live = { render, loadLanes, inspectJob, state, paintLanes, progressBar, renderJob };',
    );
    assert.notEqual(instrumented, source, 'consolidation instrumentation anchor missing');
    vm.runInContext(instrumented, ctx, { filename: consolidationPath });
    assert.ok(ctx.__live, 'consolidation instrumentation failed');
    const pending = () => timers.filter(t => !t.cancelled && !t.fired);
    const fire = async t => { t.fired = true; clockOffset += t.ms; await t.fn(); await new Promise(r => setImmediate(r)); };
    return { ctx, elements, actions, visibility(hidden) { ctx.document.hidden = hidden; listeners.visibilitychange(); }, setGeneration(g) { generation = g; }, timers, calls, modal, pending, fire, setResponse(fn) { nextResponse = fn; } };
}

const RUNNING = { status: 'ok', parallelism_model: 'one_worker_per_space', service_config: { batch_size: 2 },
    lanes: [{ space_id: 'demo', lane_state: 'running', running_job: { job_id: 'j1' }, queued_count: 0, latest_jobs: [] }] };
const QUEUED = { status: 'ok', lanes: [{ space_id: 'demo', lane_state: 'queued', running_job: null, queued_count: 1, latest_jobs: [] }] };
const IDLE = { status: 'ok', lanes: [{ space_id: 'demo', lane_state: 'idle', running_job: null, queued_count: 0, latest_jobs: [] }] };

const settle = () => new Promise(r => setImmediate(r));

// A degraded identity must not leave the user waiting for a read that cannot run.
{
    const h = harness(false);
    h.ctx.__refresh.endSession();
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} });
    await settle();
    assert.equal(h.calls.length, 0);
    assert.match(h.elements.consolLanes.innerHTML, /Refresh unavailable.*sign in again/);
    await h.ctx.__live.inspectJob('unavailable');
    assert.match(h.modal.shows.at(-1), /Refresh unavailable.*sign in again/);
    assert.equal(h.calls.length, 0);
}

// Space embeds the same view, reusing its already-authorized lane snapshot.
{
    const h = harness(false), root = fakeElement();
    h.setResponse(() => RUNNING);
    const completed = { job_id: 'j0', status: 'succeeded', guarantee: 'durable' };
    // The receipt reports durable even when the lane only reports an in-memory queue.
    h.ctx.__live.render(root, { spaceId: 'demo', embedded: true, initialLane: { ...RUNNING.lanes[0],
        guarantee: 'in_memory_best_effort', latest_jobs: [completed] } }, { epoch: 1, identity: {} });
    await settle();
    assert.equal(h.calls.length, 0, 'embedded initial lane avoids a redundant read');
    assert.equal(root.innerHTML.includes('All spaces'), false);
    assert.equal(root.innerHTML.includes('consolStale'), false);
    assert.match(h.elements.consolLanes.innerHTML, /data-job-id="j1"/);
    assert.match(h.elements.consolLanes.innerHTML, /Showing recent jobs stored in the authority database/);
    assert.match(h.elements.consolSubtitle.innerHTML, /Jobs are in progress/);
    assert.doesNotMatch(h.elements.consolSubtitle.innerHTML, /Technical details|batch size|one_worker_per_space/);
    h.setResponse(() => ({ ...RUNNING, lanes: [{ ...RUNNING.lanes[0], guarantee: 'durable', latest_jobs: [
        completed, { ...completed, job_id: 'memory', guarantee: 'in_memory_best_effort' },
        { ...completed, job_id: 'unknown', guarantee: null },
    ] }] }));
    h.ctx.__refresh.configure({ enabled: true, intervalSeconds: 15 });
    await h.fire(h.pending()[0]);
    assert.equal(h.calls[0].args.space_ids, 'demo');
    assert.match(h.elements.consolLanes.innerHTML, /Recent job history has mixed guarantees/);
    const withheld = { status: 'succeeded', redacted: true };
    h.setResponse(() => ({ ...RUNNING, lanes: [{ ...RUNNING.lanes[0], guarantee: 'durable', latest_jobs: [completed, withheld] }] }));
    await h.fire(h.pending()[0]);
    assert.match(h.elements.consolLanes.innerHTML, /Some job guarantees are unavailable/);
    assert.doesNotMatch(h.elements.consolLanes.innerHTML, /mixed guarantees/);
    h.setResponse(() => ({ ...RUNNING, lanes: [{ ...RUNNING.lanes[0], guarantee: 'durable', latest_jobs: [withheld] }] }));
    await h.fire(h.pending()[0]);
    assert.match(h.elements.consolLanes.innerHTML, /Job guarantees are unavailable for these recent records/);
    assert.doesNotMatch(h.elements.consolLanes.innerHTML, /authority database|restart/);
}

// Fresh browser is manual; enabling follows real progress using explicit IDs.
{
    const h = harness(false); h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    assert.equal(h.calls.length, 1); assert.equal(h.pending().length, 0, 'off means no periodic request');
    h.ctx.__refresh.configure({ enabled: true, intervalSeconds: 15 });
    assert.equal(h.pending()[0].ms, 15000);
    await h.fire(h.pending()[0]);
    assert.equal(h.calls[1].args.space_ids, 'demo', 'tick never runs global inventory');
    for (const seconds of [30, 60]) {
        h.ctx.__refresh.configure({ enabled: true, intervalSeconds: seconds });
        assert.equal(h.pending()[0].ms, seconds * 1000);
    }
}
{
    const h = harness();
    let response = { ...RUNNING, lanes: [...RUNNING.lanes, { ...IDLE.lanes[0], space_id: 'idle' }] };
    h.setResponse(() => response);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    await h.fire(h.pending()[0]);
    assert.equal(h.calls[1].args.space_ids, 'demo,idle', 'all painted lanes remain in scope');
    response = IDLE; await h.fire(h.pending()[0]);
    assert.equal(h.pending().length, 0, 'terminal activity stops detail/lane follow');
}
for (const change of ['route', 'session']) {
    const h = harness(); h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    if (change === 'route') h.ctx.AdminRouter.epoch = 2; else h.setGeneration(2);
    await h.fire(h.pending()[0]); assert.equal(h.calls.length, 1, change + ' stops reads');
}
{
    const h = harness(); h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    h.visibility(true); assert.equal(h.pending().length, 0);
    assert.equal(h.calls.length, 1);
    h.visibility(false); await settle(); assert.equal(h.calls.length, 2, 'one fresh read on visibility return');
    assert.equal(h.pending().length, 1);
}
// The lane payload updates an open detail; it is already the full job payload.
{
    const h = harness();
    let job = { status: 'running', job_id: 'j1', progress: { phase: 'batch_running', batch_size: 1, notes_total: 4, notes_done: 1, batches_total: 4, batches_done: 1, current_batch: 2 }, polling: { recommended: false } };
    let response = () => ({ status: 'ok', lanes: [{ space_id: 'demo', running_job: job.status === 'running' ? job : null, latest_jobs: [job] }] });
    h.setResponse(name => name === 'bank_consolidation_status' ? job : response());
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    await h.ctx.__live.inspectJob('j1');
    const calls = h.calls.filter(c => c.name === 'bank_consolidation_status').length;
    job = { ...job, progress: { phase: 'batch_running', batch_size: 1, notes_total: 4, notes_done: 3, batches_total: 4, batches_done: 3, current_batch: 4 } };
    let focusRestored = 0;
    h.ctx.document.activeElement = { dataset: { action: 'copy-value', value: 'j1' } };
    h.elements.consolJobSnapshot.contains = () => true;
    h.elements.consolJobSnapshot.querySelectorAll = () => [{ dataset: { action: 'copy-value', value: 'j1' }, focus() { focusRestored++; } }];
    await h.fire(h.pending()[0]);
    assert.equal(focusRestored, 1, 'updating the detail preserves focus on its matching action');
    assert.match(h.elements.consolJobSnapshot.innerHTML, /3\/4/);
    assert.equal(h.calls.filter(c => c.name === 'bank_consolidation_status').length, calls, 'no duplicate status read');
    assert.equal(h.modal.shows.length, 1, 'read paints the body without reopening the modal');
    job = { ...job, status: 'failed', error: '<failure>', result: { notes_total: 4, auto_compaction: { status: 'partial', recovery_required: true } } };
    await h.fire(h.pending()[0]);
    assert.match(h.elements.consolJobSnapshot.innerHTML, /Compaction incomplete/);
    assert.match(h.elements.consolJobSnapshot.innerHTML, /&lt;failure&gt;/);
    assert.equal(h.pending().length, 0);
}
for (const change of ['close', 'replace']) {
    const h = harness(); const job = { status: 'running', job_id: 'j1' };
    h.setResponse(name => name === 'bank_consolidation_status' ? job : IDLE);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    await h.ctx.__live.inspectJob('j1'); const count = h.calls.length;
    if (change === 'close') h.ctx.closeModal(); else h.ctx.showModal('Other', 'unrelated');
    await h.fire(h.pending()[0]);
    assert.equal(h.calls.length, count, change + ' stops hidden inspector');
    assert.equal(h.pending().length, 0);
}
{
    const h = harness(); let failing = false;
    const job = { status: 'running', job_id: 'j1' };
    h.setResponse(name => name === 'bank_consolidation_status' ? (failing ? { status: 'error', message: 'read failed' } : job) : IDLE);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    await h.ctx.__live.inspectJob('j1'); const before = h.elements.consolJobSnapshot.innerHTML;
    failing = true; await h.fire(h.pending()[0]);
    assert.equal(h.elements.consolJobSnapshot.innerHTML, before, 'detail read error retains snapshot');
    assert.match(h.elements.consolJobFreshness.innerHTML, /stale/);
    assert.equal(h.pending()[0].ms, 30000, 'first failure backs off');
    await h.fire(h.pending()[0]); assert.equal(h.pending()[0].ms, 60000);
    failing = false; await h.fire(h.pending()[0]); assert.equal(h.pending()[0].ms, 15000);
}

// Job-first layout, valid terminal history, active exclusion and honest unknowns.
{
    const h = harness();
    h.setResponse(() => ({ status: 'ok', lanes: [{ space_id: 'demo', lane_state: 'running', queued_count: 1,
        running_job: { job_id: 'active', status: 'running', scope_label: 'All agents' },
        queued_jobs: [{ job_id: 'queued', status: 'queued', queue_position: 2, scope_label: 'Agent B' }],
        latest_jobs: [
            { job_id: 'active', status: 'succeeded', finished_at: '2026-09-09T14:00:00Z' },
            { job_id: 'old', status: 'succeeded', finished_at: '2026-09-09T10:00:00Z' },
            { job_id: 'new', status: 'failed', finished_at: '2026-09-09T12:00:00Z', result: { status: 'partial' }, error: '<unsafe>' },
            { job_id: 'new', status: 'failed', finished_at: '2026-09-09T12:00:00Z' },
            { job_id: 'bad-date', status: 'failed', finished_at: 'not-a-date' },
            { job_id: 'unknown', status: 'future_state' },
        ] }, { space_id: 'idle-space', lane_state: 'idle', queued_count: 0, latest_jobs: [] }] }));
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    const html = h.elements.consolLanes.innerHTML;
    assert.ok(html.includes('In progress') && html.includes('Recent history'), 'jobs replace the lane inventory');
    assert.equal(html.includes('Total spaces'), false, 'inventory metrics removed');
    assert.equal(html.includes('idle-space'), false, 'idle spaces do not produce rows');
    for (const id of ['active', 'queued', 'old', 'new', 'bad-date', 'unknown']) {
        assert.equal(html.split(`data-job-id="${id}"`).length - 1, 1, `job ${id} rendered once`);
    }
    assert.ok(html.indexOf('data-job-id="new"') < html.indexOf('data-job-id="old"'), 'history sorted by valid finish time');
    assert.ok(html.includes('Partial completion'), 'partial outcome visible');
    assert.ok(html.indexOf('data-job-id="old"') < html.indexOf('data-job-id="bad-date"'), 'undated terminals follow dated history');
    assert.ok(html.includes('Completion time unavailable'), 'invalid terminal timestamp is diagnosed');
    assert.ok(html.includes('Unknown') && html.includes('future_state'), 'unrecognized state never becomes idle');
    assert.ok(html.includes('&lt;unsafe&gt;') && !html.includes('<unsafe>'), 'job errors escaped');
    assert.equal(h.calls.length, 1, 'render never scans stale banks or performs per-space calls');
}

// Missing counters never manufacture a percentage or zero.
{
    const h = harness();
    for (const progress of [{ notes_total: 9 }, { notes_done: 3 }, { notes_total: 9, notes_done: NaN }, { notes_total: -9, notes_done: 1 }]) {
        const html = h.ctx.__live.progressBar(progress);
        assert.ok(html.includes('consol-bar-indeterminate'), 'incomplete progress remains indeterminate');
        assert.equal(html.includes('0/9'), false, 'missing done is not zero');
        assert.equal(html.includes('NaN'), false, 'non-finite counter never displayed');
    }
}

// Scoped load, picker from the aggregate response, and stale bulk capture stay scoped.
{
    const h = harness();
    h.setResponse(name => name === 'bank_stale_spaces'
        ? { status: 'ok', spaces: [{ space_id: 'demo', live_notes_count: 7 }, { space_id: 'other', live_notes_count: 9 }], total_spaces: 2, total_stale: 2, min_notes: 5, min_age_days: 5 }
        : { status: 'ok', lanes: [RUNNING.lanes[0], { space_id: 'other', running_job: { job_id: 'other-job', status: 'running' }, queued_count: 0 }] });
    const root = fakeElement();
    h.ctx.__live.render(root, { spaceId: 'demo' }, { identity: { token_hash: 'sha256:a', client_name: 'owner', permissions: ['manage'] }, epoch: 1 });
    await settle();
    assert.equal(h.calls[0].args.space_ids, 'demo', 'scoped entry uses the explicit target');
    assert.ok(root.innerHTML.includes('All spaces'), 'scope has a clear exit');
    assert.equal(h.elements.consolLanes.innerHTML.includes('other-job'), false, 'unrelated jobs excluded');
    h.actions['consol-picker']();
    assert.ok(h.modal.shows.at(-1).includes('demo'), 'picker consumes the last response');
    assert.equal(h.calls.length, 1, 'opening picker does not scan spaces');
    await h.actions['consol-stale-scan']();
    assert.equal(h.elements.consolStaleResults.innerHTML.includes('other'), false, 'stale rows scoped');
    await h.actions['consol-stale-all']();
    assert.ok(h.modal.shows.at(-1).includes('demo') && !h.modal.shows.at(-1).includes('<li><code>other'), 'bulk confirmation captures only the visible scope');
}

// Manual read during the same view's tick shares its outstanding cycle.
{
    const h = harness(); h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { epoch: 1, identity: {} }); await settle();
    let resolve; h.setResponse(() => new Promise(r => { resolve = r; }));
    const tick = h.fire(h.pending()[0]); await settle();
    const manual = h.ctx.__refresh.refresh(); await settle();
    assert.equal(h.calls.length, 2, 'same view has only one in-flight cycle');
    resolve(IDLE); await tick; await manual;
    assert.equal(h.pending().length, 0);
}

// Errors retain the last successful snapshot, clearly labeled with update time.
{
    const h = harness();
    h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    const before = h.elements.consolLanes.innerHTML;
    h.setResponse(() => ({ status: 'error', message: 'queue unavailable' }));
    await h.fire(h.pending()[0]); await settle();
    assert.equal(h.elements.consolLanes.innerHTML, before, 'refresh error retains the last rows');
    assert.ok(h.elements.consolFreshness.innerHTML.includes('stale') && h.elements.consolFreshness.innerHTML.includes('<time>'), 'stale data carries the last success timestamp');
}

// A response from a former session cannot repaint or arm a new session, even
// if the login overlay is already hidden again and route epoch did not change.
{
    const h = harness();
    let resolve;
    h.setResponse(() => new Promise(r => { resolve = r; }));
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    h.setGeneration(2);
    h.elements.consolLanes.innerHTML = 'new session';
    resolve(RUNNING); await settle();
    assert.equal(h.elements.consolLanes.innerHTML, 'new session', 'old-session response dropped');
    assert.equal(h.pending().length, 0, 'old-session response cannot schedule another read');
}

// A decoded comma/path/oversized target cannot widen a scoped request.
for (const spaceId of ['demo,other', '../other', 'a'.repeat(65)]) {
    const h = harness();
    const root = fakeElement();
    h.ctx.__live.render(root, { spaceId }, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    assert.equal(h.calls.length, 0, 'invalid scope makes no tool request');
    assert.ok(root.innerHTML.includes('Invalid space id'));
}

{
    const h = harness();
    h.setResponse(() => RUNNING);
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    h.ctx.AdminRouter.epoch = 2;
    h.ctx.document.hidden = true;
    await h.fire(h.pending()[0]); await settle();
    assert.equal(h.pending().length, 0, 'stale route never re-arms a hidden-tab timer');
}

for (const status of ['constructor', '__proto__', 'toString']) {
    const h = harness();
    h.ctx.__live.paintLanes({ lanes: [{ space_id: 'demo', lane_state: 'idle', latest_jobs: [{ job_id: 'unknown-prototype-key', status }] }] });
    assert.ok(h.elements.consolLanes.innerHTML.includes('Unknown'), 'prototype keys remain unknown states');
    assert.ok(h.elements.consolLanes.innerHTML.includes(`<code>${status}</code>`), 'raw unknown state stays inspectable');
}

// F4 sibling: a bounded tick has no evidence about denied spaces it did not read.
{
    const h = harness();
    h.setResponse(() => ({ ...RUNNING, denied_spaces: [
        { space_id: 'denied-a', message: 'first refusal' },
        { space_id: 'denied-b', message: 'other refusal' },
    ] }));
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    h.setResponse(() => RUNNING);
    await h.fire(h.pending()[0]); await settle();
    assert.equal(h.calls.at(-1).args.space_ids, 'demo', 'tick only reads loaded lane IDs');
    assert.ok(h.elements.consolLanes.innerHTML.includes('denied-a') && h.elements.consolLanes.innerHTML.includes('denied-b'), 'scoped tick preserves unrequested access denials');
    h.setResponse(() => ({ ...RUNNING, denied_spaces: [{ space_id: 'denied-a', message: 'updated refusal' }] }));
    await h.ctx.__live.loadLanes(1, ['demo', 'denied-a']);
    assert.equal(h.elements.consolLanes.innerHTML.includes('first refusal'), false, 'requested denial is replaced');
    assert.ok(h.elements.consolLanes.innerHTML.includes('updated refusal') && h.elements.consolLanes.innerHTML.includes('other refusal'));
    h.setResponse(() => ({ ...RUNNING, lanes: [...RUNNING.lanes, { ...IDLE.lanes[0], space_id: 'denied-a' }] }));
    await h.ctx.__live.loadLanes(1, ['demo', 'denied-a']);
    assert.equal(h.elements.consolLanes.innerHTML.includes('updated refusal'), false, 'successful re-read clears only its target denial');
    assert.ok(h.elements.consolLanes.innerHTML.includes('other refusal'));
    h.setResponse(() => IDLE);
    await h.ctx.__live.loadLanes(1);
    assert.equal(h.elements.consolLanes.innerHTML.includes('other refusal'), false, 'full successful read replaces the entire denied set');
}

// F5: no lane visibility is distinct from visible, inactive spaces and denials.
{
    const h = harness();
    h.ctx.__live.paintLanes({ lanes: [], denied_spaces: [] });
    assert.ok(h.elements.consolLanes.innerHTML.includes('No spaces visible'), 'empty registry shows missing visibility');
    assert.equal(h.elements.consolLanes.innerHTML.includes('No jobs in progress'), false, 'missing visibility is not quiet activity');
    h.ctx.__live.paintLanes(IDLE);
    assert.ok(h.elements.consolLanes.innerHTML.includes('No jobs in progress'), 'visible inactive spaces retain the jobs empty state');
    assert.equal(h.elements.consolLanes.innerHTML.includes('No spaces visible'), false);
    h.ctx.__live.paintLanes({ lanes: [], denied_spaces: [{ space_id: 'denied', message: 'permission refused' }] });
    assert.ok(h.elements.consolLanes.innerHTML.includes('permission refused'), 'denied state keeps the real cause');
    assert.equal(h.elements.consolLanes.innerHTML.includes('No spaces visible'), false);
}

// F6: the expanded scan panel can collapse without another scan, and a late
// scan cannot update the closed panel or its cache. Reopening explicitly scans.
{
    const h = harness();
    h.setResponse(() => IDLE);
    h.ctx.__live.render(fakeElement(), {}, { identity: { token_hash: 'sha256:a' }, epoch: 1 });
    await settle();
    let resolve;
    h.setResponse(() => new Promise(r => { resolve = r; }));
    h.actions['consol-stale-toggle']();
    assert.ok(h.elements.consolStale.innerHTML.includes('data-action="consol-stale-toggle"') && h.elements.consolStale.innerHTML.includes('Hide notes'), 'expanded panel offers a collapse control');
    assert.ok(h.elements.consolStale.innerHTML.includes('aria-expanded="true"'));
    assert.equal(h.calls.length, 2, 'opening performs exactly one scan');
    h.actions['consol-stale-toggle']();
    assert.equal(h.ctx.__live.state.staleMode, false);
    assert.ok(h.elements.consolStale.innerHTML.includes('Find notes') && !h.elements.consolStale.innerHTML.includes('consolStaleMinNotes'));
    assert.ok(h.elements.consolStale.innerHTML.includes('aria-expanded="false"'));
    assert.equal(h.calls.length, 2, 'collapsing performs no tool call');
    resolve({ status: 'ok', spaces: [{ space_id: 'demo' }], min_notes: 5, min_age_days: 5 });
    await settle();
    assert.equal(h.ctx.__live.state.staleData, null, 'late scan cannot repopulate a collapsed panel cache');
    h.setResponse(() => ({ status: 'ok', spaces: [], min_notes: 5, min_age_days: 5 }));
    h.actions['consol-stale-toggle']();
    await settle();
    assert.equal(h.calls.length, 3, 'reopening scans explicitly, with no lane reload');
    assert.equal(h.calls.at(-1).name, 'bank_stale_spaces');
}

// #1198: in the React document the view publishes the whole screen. It keeps
// every read and guard; no legacy markup is painted and snapshots are copies.
function reactHarness(enabled = false) {
    const published = [];
    const h = harness(enabled, { external: () => true, publish: view => published.push(view) });
    const mount = fakeElement();
    const root = { ...fakeElement(), get firstElementChild() { return mount; } };
    const last = () => published.at(-1);
    // React owns these nodes once the screen is published: the view never writes them.
    const untouched = () => ['consolSubtitle', 'consolFreshness', 'consolLanes', 'consolStale', 'consolStaleResults', 'consolJobFreshness']
        .forEach(id => assert.equal(h.elements[id].innerHTML, '', `${id} stays React-owned`));
    // Snapshots come from the view's realm: compare plain copies.
    return { ...h, published, mount, root, last, untouched, snapshot: () => JSON.parse(JSON.stringify(last().snapshot)) };
}
const FAILED_JOB = { job_id: 'jf', status: 'failed', space_id: 'demo', finished_at: '2026-10-11T08:30:00Z', error: '<b>boom</b>',
    progress: { phase: 'failed', batch_size: 2, notes_total: 4, notes_done: 2, batches_total: 2, batches_done: 1 },
    result: { status: 'partial', failed_batch: 2, notes_total: 4, notes_processed: 2, notes_deleted: 2, batches_total: 2, batches_completed: 1 } };
const RUNNING_TILES = { job_id: 'j1', status: 'running', space_id: 'demo', started_at: '2026-10-11T08:00:00Z',
    progress: { phase: 'batch_running', batch_size: 2, notes_total: 4, notes_done: 2, batches_total: 2, batches_done: 1, current_batch: 2 } };
const LANES = { status: 'ok', parallelism_model: 'one_worker_per_space', service_config: { batch_size: 2 },
    lanes: [{ space_id: 'demo', lane_state: 'running', running_job: RUNNING_TILES, queued_count: 0, latest_jobs: [FAILED_JOB], guarantee: 'in_memory_best_effort' }],
    denied_spaces: [{ space_id: 'hidden', message: 'Denied <i>x</i>' }] };

// Global screen: one published, frozen, copied snapshot per paint; no legacy markup.
{
    const h = reactHarness();
    // A private copy: this scenario mutates the controller's data below.
    h.setResponse(name => name === 'bank_consolidation_queues' ? JSON.parse(JSON.stringify(LANES)) : {});
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    assert.equal(h.root.innerHTML, '<div class="consolidation-page-mount"></div>');
    assert.equal(h.last().mount, h.mount);
    assert.equal(h.snapshot().lanes, null, 'loading before the first read');
    await settle(); await settle();
    assert.deepEqual(h.calls.map(c => c.name), ['bank_consolidation_queues']);
    h.untouched();
    const raw = h.last().snapshot, s = h.snapshot();
    assert.ok(Object.isFrozen(raw) && Object.isFrozen(raw.lanes.active[0]), 'deeply frozen snapshot');
    assert.equal(s.lanes.state, 'ok');
    assert.deepEqual(s.lanes.active.map(r => [r.job_id, r.status, r.severity]), [['j1', 'Running', 'warn']]);
    assert.deepEqual(s.lanes.active[0].tiles.runs, [['done', 2], ['active', 2]]);
    assert.deepEqual(s.lanes.history.map(r => [r.job_id, r.status, r.partial, r.error]), [['jf', 'Failed', true, '<b>boom</b>']]);
    assert.equal(s.lanes.history[0].tiles, null, 'terminal rows draw no tiles in the list');
    assert.deepEqual(s.lanes.denied, [{ space_id: 'hidden', message: 'Denied <i>x</i>' }]);
    assert.equal(Object.hasOwn(s.lanes, 'jobs'), false, 'raw jobs never cross the boundary');
    assert.deepEqual(s.subtitle, { live: 'Jobs are in progress. Use Auto-refresh to follow them.' });
    assert.deepEqual([s.stale.open, s.stale.scan.phase], [false, 'idle']);
    h.ctx.__live.state.data.lanes[0].running_job.job_id = 'mutated';
    assert.equal(raw.lanes.active[0].job_id, 'j1', 'a copy, not the controller state');
}

// #3101: the published history rows of the QA 1.7.0 RC2 shape. A run that
// completed no batch is not partial; the cause comes from `diagnostic` only.
{
    const h = reactHarness();
    const quota = { cause: 'provider_quota_exhausted', category: 'permanent', phase: 'generation',
        acquired: { notes: 0, batches: 0 }, remaining: { notes: 5, batches: 1 } };
    const rc2 = { job_id: 'jq', status: 'failed', space_id: 'demo', finished_at: '2026-10-11T09:00:00Z',
        error: 'Consolidation stopped at batch 1/1 (batch_llm_failed): 0/1 batches completed.', diagnostic: quota,
        result: { status: 'error', failure_reason: 'batch_llm_failed', notes_total: 5, notes_processed: 0, batches_total: 1, batches_completed: 0 } };
    const nested = { ...rc2, job_id: 'jn', diagnostic: undefined, result: { ...rc2.result, diagnostic: { ...quota, cause: 'future_cause' } } };
    const lanes = { ...LANES, lanes: [{ ...LANES.lanes[0], latest_jobs: [rc2, nested, FAILED_JOB] }] };
    h.setResponse(name => name === 'bank_consolidation_queues' ? JSON.parse(JSON.stringify(lanes)) : {});
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    await settle(); await settle();
    const s = h.snapshot();
    assert.deepEqual(s.lanes.history.map(r => [r.job_id, r.severity, r.partial, r.cause]), [
        ['jq', 'error', false, { code: 'provider_quota_exhausted', label: 'The AI provider refused the request: the account quota is used up.' }],
        ['jn', 'error', false, { code: 'future_cause', label: 'future_cause' }],
        ['jf', 'error', true, null],
    ]);
}

// A failed refresh keeps the last lanes and marks them stale with the reason.
{
    const h = reactHarness();
    let fail = false;
    h.setResponse(name => name === 'bank_consolidation_queues' ? (fail ? { status: 'error', message: 'Gateway <timeout>' } : LANES) : {});
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    await settle(); await settle();
    fail = true;
    await h.actions['consol-refresh']();
    await settle(); await settle();
    const s = h.snapshot();
    assert.deepEqual([s.freshness.stale, s.freshness.message], [true, 'Gateway <timeout>']);
    assert.equal(s.lanes.active[0].job_id, 'j1', 'the last lanes stay visible');
    h.untouched();
}

// Invalid scope and unavailable refresh never read.
{
    const h = reactHarness();
    h.ctx.__live.render(h.root, { spaceId: '../x' }, { epoch: 1, identity: {} });
    await settle();
    assert.equal(h.snapshot().invalid, true);
    assert.equal(h.calls.length, 0);
    const u = reactHarness();
    u.ctx.__refresh.endSession();
    u.ctx.__live.render(u.root, {}, { epoch: 1, identity: {} });
    await u.ctx.__live.inspectJob('j1');
    await settle();
    assert.match(u.snapshot().unavailable, /Refresh unavailable/);
    assert.equal(u.snapshot().inspector.refreshUnavailable, true);
    assert.equal(u.calls.length, 0);
}

// The published inspector: loading, job, dismissal, and no late repaint.
{
    const h = reactHarness();
    let release;
    h.setResponse(name => name === 'bank_consolidation_queues' ? LANES
        : new Promise(resolve => { release = () => resolve({ ...FAILED_JOB }); }));
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    await settle(); await settle();
    const opening = h.ctx.__live.inspectJob('jf');
    await settle();
    assert.equal(h.snapshot().inspector.jobId, 'jf');
    assert.equal(h.snapshot().inspector.job, null, 'loading');
    release(); await opening; await settle();
    const inspector = h.snapshot().inspector;
    assert.equal(inspector.job.status, 'failed');
    assert.equal(inspector.job.error, '<b>boom</b>');
    assert.deepEqual(inspector.job.tiles.runs, [['done', 2], ['error', 2]]);
    h.last().dismissInspector();
    assert.equal(h.snapshot().inspector, null);
    const count = h.published.length;
    h.last().dismissInspector();
    assert.equal(h.published.length, count, 'a second dismissal is inert');
    // A status read still in flight when the drawer closes is dropped.
    h.setResponse(name => name === 'bank_consolidation_queues' ? LANES
        : new Promise(resolve => { release = () => resolve({ ...FAILED_JOB, status: 'succeeded' }); }));
    const late = h.ctx.__live.inspectJob('jf');
    await settle();
    assert.equal(h.snapshot().inspector.job, null);
    h.last().dismissInspector();
    release(); await late; await settle();
    assert.equal(h.snapshot().inspector, null, 'no repaint of a dismissed inspector');
    assert.equal(h.ctx.__live.state.inspector.data, null, 'the late payload is not adopted');
    h.untouched();
}

// Stale scan and all-stale: draft thresholds are clamped, the confirmed set is
// submitted once, and the summary survives the refresh that follows it.
{
    const h = reactHarness();
    const STALE = { status: 'ok', total_spaces: 3, min_notes: 1, min_age_days: 0, spaces: [{ space_id: 'demo', live_notes_count: 9, oldest_note_age_days: 6, oldest_note_timestamp: '2026-10-01T00:00:00Z' }, { space_id: 'other', live_notes_count: 7 }], denied_spaces: [] };
    let gate;
    h.setResponse(name => name === 'bank_consolidation_queues' ? LANES : name === 'bank_stale_spaces' ? STALE
        : new Promise(resolve => { gate = () => resolve({ status: 'queued', message: 'Queued' }); }));
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    await settle(); await settle();
    h.actions['consol-stale-toggle']();
    await settle();
    h.last().change('minNotes', 0);
    h.last().change('minAgeDays', null);
    h.last().change('unknown', 3);
    assert.deepEqual(h.snapshot().stale.draft, { minNotes: 0, minAgeDays: null });
    await h.actions['consol-stale-scan']();
    assert.deepEqual(JSON.parse(JSON.stringify(h.calls.at(-1))), { name: 'bank_stale_spaces', args: { min_notes: 1, min_age_days: 0 } });
    assert.deepEqual(h.snapshot().stale.draft, { minNotes: 1, minAgeDays: 0 });
    h.last().change('minNotes', 7);
    h.last().change('minAgeDays', 3);
    await h.actions['consol-stale-scan']();
    assert.deepEqual(JSON.parse(JSON.stringify(h.calls.at(-1).args)), { min_notes: 7, min_age_days: 3 }, 'the scan reads the published draft');
    const scan = h.snapshot().stale.scan;
    assert.equal(scan.phase, 'ok');
    assert.deepEqual(scan.rows.map(r => [r.space_id, r.notes, r.age, r.oldest]), [['demo', '9', '6', '2026-10-01T00:00:00Z'], ['other', '7', '—', '']]);
    const flow = h.actions['consol-stale-all']();
    assert.equal(h.snapshot().bulk.phase, 'loading');
    await flow;
    const confirm = h.snapshot().bulk;
    assert.deepEqual([confirm.phase, confirm.spaces], ['confirm', ['demo', 'other']]);
    assert.match(confirm.scopeCopy, /All agents/);
    const before = h.calls.length;
    h.last().confirmBulk();
    assert.equal(h.snapshot().bulk.submitting, true);
    h.last().confirmBulk();
    await settle();
    assert.equal(h.calls.length - before, 1, 'a second confirmation never submits twice');
    gate(); await settle(); gate(); await settle(); await settle();
    assert.deepEqual(h.calls.slice(before).map(c => [c.name, c.args.space_id]), [['bank_consolidate', 'demo'], ['bank_consolidate', 'other']]);
    const summary = h.snapshot().bulk;
    assert.equal(summary.phase, 'summary');
    assert.deepEqual(summary.results.map(r => [r.space_id, r.status, r.severity]), [['demo', 'queued', 'ok'], ['other', 'queued', 'ok']]);
    // The router refresh after submission re-renders the route once with it.
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    assert.equal(h.snapshot().bulk.phase, 'summary');
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    assert.equal(h.snapshot().bulk, null, 'a later visit never resurrects it');
    h.untouched();
}

// A former session's callbacks and reads cannot repaint.
{
    const h = reactHarness();
    h.setResponse(name => name === 'bank_consolidation_queues' ? LANES : {});
    h.ctx.__live.render(h.root, {}, { epoch: 1, identity: { token_hash: 'a', permissions: ['admin'] } });
    await settle(); await settle();
    const old = h.last(), count = h.published.length;
    h.setGeneration(2);
    old.change('minNotes', 9);
    old.dismissInspector();
    await h.ctx.__live.loadLanes(1);
    assert.equal(h.published.length, count, 'nothing is published for a former session');
}

console.log('admin consolidation live refresh runtime: ok');
