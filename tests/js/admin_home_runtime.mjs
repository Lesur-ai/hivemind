import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';

const dashboardPath = process.argv[2];
const root = process.cwd();
const source = file => fs.readFileSync(path.join(root, 'src/live_mem/static/js/admin', file), 'utf8');
const PAYLOADS = JSON.parse(fs.readFileSync(path.join(root, 'tests/e2e/fixtures/dashboard-698-payloads.json'), 'utf8'));
const clone = value => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
function element() {
    const parts = new Map();
    return {
        innerHTML: '', textContent: '', dataset: {}, value: '', disabled: false, hidden: false, isConnected: true,
        clientWidth: 1100, style: { setProperty() {} }, children: [], parentNode: null, scrollTop: 0, listeners: {},
        querySelector(key) { if (!parts.has(key)) parts.set(key, element()); return parts.get(key); },
        querySelectorAll() { return []; }, addEventListener(name, fn) { this.listeners[name] = fn; }, setAttribute() {},
        appendChild(child) { return this.insertBefore(child, null); },
        insertBefore(child, before) {
            if (child === before) return child;
            if (child.parentNode) child.parentNode.children.splice(child.parentNode.children.indexOf(child), 1);
            const index = before ? this.children.indexOf(before) : this.children.length;
            this.children.splice(index, 0, child); child.parentNode = this; child.isConnected = true; return child;
        },
        remove() { if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); this.parentNode = null; this.isConnected = false; },
        classList: { contains: () => true, toggle(name, on) { (this.owner.classes ||= new Set())[on ? 'add' : 'delete'](name); } },
        contains() { return false; }, scrollIntoView() { this.scrolled = (this.scrolled || 0) + 1; },
    };
}
const node = () => { const value = element(); value.classList.owner = value; return value; };
const IDS = ['dashFilters', 'dashScope', 'dashCoverage', 'dashNotice', 'dashActive', 'dashKpis', 'dashTimeline', 'dashResults', 'dashRanking',
    'dashDurations', 'dashCompaction', 'dashLong', 'dashMatrix', 'dashBacklog', 'dashService', 'dashOperations', 'dashInventoryFreshness',
    'dashboardRoot', 'opsNotices', 'dashCardScope', 'dashRecentSpaces', 'dashSpacesEmpty', 'dashStartConsolidationBtn', 'dashJobFreshness', 'analyticsPanels'];
const ANALYTICS = ['space_activity_summary', 'space_activity_operations'];

function liveLane(space) {
    const base = { space_id: space, lane_state: 'idle', queued_count: 0, running_job: null, queued_jobs: [], latest_jobs: [] };
    if (space === 'billing-api') return { ...base, lane_state: 'running', running_job: { job_id: 'job-live-698', space_id: space, status: 'running', scope_label: 'All agents', requested_by: 'operator', started_at: '2026-10-12T10:02:40Z',
        progress: { phase: 'batch_running', batch_size: 8, notes_done: 24, notes_total: 61, batches_done: 3, batches_total: 8, current_batch: 4 } } };
    if (space === 'infra') return { ...base, lane_state: 'running', manual_compaction: { job_id: 'compact-live-698', kind: 'manual_compaction', space_id: space, status: 'running', started_at: '2026-10-12T10:03:50Z' } };
    return base;
}

function harness(count = 21, enabled = false, external = false) {
    const actions = {}, views = {}, listeners = {}, elements = {}, calls = [], timers = [], storageWrites = [], published = [];
    IDS.forEach(id => { elements[id] = node(); });
    elements.adminModal = { style: { display: 'none' } };
    let generation = 1;
    // #2163: since #804 the shared scheduler reads a view only once its Date.now()
    // deadline is reached, so firing a fake timer advances this clock by the
    // timer's delay, as elapsed browser time would.
    let clockOffset = 0;
    class HarnessDate extends Date {
        constructor(...args) { super(...(args.length ? args : [Date.now() + clockOffset])); }
        static now() { return Date.now() + clockOffset; }
    }
    const fire = timer => { timer.fired = true; clockOffset += timer.ms; return timer.fn(); };
    let inventory = { status: 'ok', spaces: Array.from({ length: count }, (_, i) => ({ space_id: `space-${i + 1}`, last_consolidation: new Date(Date.UTC(2026, 8, 30, 8, 0, count - i)).toISOString(), consolidation_count: i + 1, total_notes_processed: (i + 1) * 12 })) };
    const summaryFor = args => clone(PAYLOADS[`summary_admin_${args.window === '24h' || args.window === '30d' ? args.window : '7d'}`]);
    let response = (name, args) => {
        if (name === 'space_list') return inventory;
        if (name === 'space_activity_summary') return summaryFor(args);
        if (name === 'space_activity_operations') {
            if (String(args.outcomes || '').includes('running')) return clone(PAYLOADS.operations_active);
            return clone(args.cursor === 'cursor-admin-7d-page-2' ? PAYLOADS.operations_admin_7d_page2 : PAYLOADS.operations_admin_7d_page1);
        }
        if (name === 'bank_consolidation_queues') return { status: 'ok', lanes: String(args.space_ids).split(',').filter(Boolean).map(liveLane), denied_spaces: [] };
        return { status: 'error', message: 'unexpected ' + name };
    };
    let identity = { permissions: ['admin'], client_name: 'Alice' };
    const ctx = {
        console, Map, Set, URL, Object, Date: HarnessDate, window: { innerHeight: 900, addEventListener(name, fn) { (listeners[name] ||= []).push(fn); } }, esc, icon: () => '', cache: {}, renderTimestamp: value => `<time>${esc(value)}</time>`, truncateMiddle: value => value,
        copyable: esc, statusDot: (kind, label) => `<span data-severity="${kind}">${esc(label)}</span>`, pageHeader: (title, actions) => `<header>${title}${actions}</header>`, panel: value => value,
        dataTable: (_, body) => body, serverMessage: esc, monoBlock: esc,
        renderAutoCompaction: result => result && result.auto_compaction ? `<section>${esc(result.auto_compaction.status)}</section>` : '',
        stateLoading: value => value || 'loading', stateError: value => esc(value.title), stateEmpty: value => `${value.compact ? '<p data-compact>' : '<h3>'}${esc(value.title)}${value.actionHtml || ''}`, stateUnavailable: esc,
        showToast() {}, checkPortalServices() { throw Error('health probe forbidden'); },
        showModal(title, html) { if (elements.dashJobSnapshot) elements.dashJobSnapshot.isConnected = false; elements.dashJobSnapshot = element(); elements.dashJobFreshness = element(); elements.adminModal.style.display = 'flex'; elements.adminModal.title = title; elements.adminModal.body = html; },
        closeModal() { elements.adminModal.style.display = 'none'; ctx.closed = (ctx.closed || 0) + 1; },
        openConsolidationLauncher(options) { ctx.launch = options; },
        currentSessionGeneration: () => generation, sessionGenerationIsCurrent: value => value === generation,
        _ctx: () => ({ identity, epoch: ctx.AdminRouter.epoch, sessionGeneration: generation }),
        AdminRouter: { epoch: 1, go(route) { ctx.went = route; (ctx.goes ||= []).push(route); }, record(path) { ctx.recorded.push(path); } },
        recorded: [],
        toolCapabilityHint: () => ({ available: true }), AdminViews: { register: (name, fn) => { views[name] = fn; } },
        portalSessionIsReadOnly: value => !(value.permissions || []).some(permission => ['write', 'manage', 'admin'].includes(permission)),
        registerAction: (name, fn) => { actions[name] = fn; },
        CustomEvent: function(type) { this.type = type; },
        document: { hidden: false, activeElement: null, getElementById: id => elements[id] || null, createElement: node,
            querySelector: () => null, querySelectorAll: () => [],
            addEventListener(name, fn) { (listeners[name] ||= []).push(fn); },
            dispatchEvent(event) { (listeners[event.type] || []).forEach(fn => fn(event)); } },
        localStorage: { getItem: () => JSON.stringify({ enabled, intervalSeconds: 15 }), setItem: (key, value) => storageWrites.push([key, value]) },
        setTimeout(fn, ms) { const timer = { fn, ms, cancelled: false }; timers.push(timer); return timer; },
        clearTimeout(timer) { if (timer) timer.cancelled = true; },
        callTool: async (name, args) => { calls.push({ name, args: clone(args) }); return response(name, args); },
    };
    if (external) ctx.HivemindLegacyHost = { dashboardView: { external: () => true, publish: view => published.push(view) } };
    vm.createContext(ctx);
    vm.runInContext(source('portal-refresh.js') + '\nglobalThis.refresh = PortalRefresh;', ctx);
    vm.runInContext(source('views-consolidation.js'), ctx);
    for (const file of ['dashboard-model.js', 'dashboard-charts.js', 'dashboard-panels.js']) vm.runInContext(source(file), ctx);
    vm.runInContext(fs.readFileSync(dashboardPath, 'utf8'), ctx);
    ctx.refresh.beginSession();
    const content = element();
    const render = () => views.dashboard(content, {}, { epoch: ctx.AdminRouter.epoch, sessionGeneration: generation, identity });
    // #1458: the operation list, active work, scoped detail and service diagnostics live in the Operations destination.
    const renderOps = (query = '') => views.operations(content, { query }, { epoch: ctx.AdminRouter.epoch, sessionGeneration: generation, identity });
    // #1459: the statistics the Dashboard used to paint moved to Analytics; Home keeps the inventory.
    const renderAnalytics = (query = '') => views.analytics(content, { query }, { epoch: ctx.AdminRouter.epoch, sessionGeneration: generation, identity });
    const pending = () => timers.filter(timer => !timer.cancelled && !timer.fired);
    const tick = async () => { const timer = pending()[0]; assert.ok(timer, 'eligible Home must keep following even idle'); await fire(timer); await settle(); };
    const rootListeners = () => content.querySelector('#dashPage').listeners;
    return { ctx, actions, calls, elements, content, render, renderOps, renderAnalytics, pending, tick, fire, storageWrites, rootListeners, published,
        setResponse(fn) { const previous = response; response = (name, args) => fn(name, args, previous); },
        setIdentity(value) { identity = value; },
        change(filter, value) { rootListeners().change({ target: { dataset: { filter }, value } }); },
        resize(width, height) { elements.dashRecentSpaces.clientWidth = width; ctx.window.innerHeight = height; (listeners.resize || []).forEach(fn => fn()); },
        nextSession() { generation++; }, setInventory(value) { inventory = value; },
        analytics() { return calls.filter(call => ANALYTICS.includes(call.name)); },
        since(index) { return calls.slice(index).map(call => call.name); } };
}

// ═══════════════ Lightweight inventory ranks every space before cards are selected ═══════════════
{
    const statistics = harness(); statistics.renderAnalytics(); await settle();
    assert.deepEqual(statistics.calls.map(call => call.name).sort(), ['space_activity_summary', 'space_list'],
        'Analytics entry (#1458, #1459): the inventory and the summary only; no operations page, no active-work lookup, no queue read');
    const h = harness(); h.render(); await settle();
    assert.deepEqual(h.calls.map(call => call.name), ['space_list'],
        'Home entry (#1459): the inventory only; its statistics moved to Analytics');
    assert.equal(h.calls.find(call => call.name === 'space_list').args.include_counts, false);
    assert.equal(h.elements.dashRecentSpaces.children.length, 6);
    assert.equal(h.ctx.cache.spaces, undefined, 'lightweight snapshot cannot poison shared cache');
    assert.equal(h.pending().length, 0);
    h.ctx.refresh.configure({ enabled: true, intervalSeconds: 15 });
    const before = h.calls.length;
    await h.tick();
    assert.ok(!h.since(before).includes('space_list'), 'an automatic cycle never re-reads the inventory');
    h.h = null;
    h.resize(1100, 800); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 6, '800px viewport retains the minimum two rows');
    h.resize(700, 1024); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 4);
    h.resize(340, 844); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 2);
    h.resize(1500, 4000); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 12, 'hard maximum');
    h.setInventory({ status: 'ok', spaces: [
        { space_id: 'never' }, { space_id: 'bad', last_consolidation: 'yesterday' },
        { space_id: 'bad-day', last_consolidation: '2026-02-30T00:00:00Z' },
        { space_id: 'no-zone', last_consolidation: '2026-09-30T08:00:00' },
        { space_id: 'zeta', last_consolidation: '2026-09-30T08:00:00Z' },
        { space_id: 'alpha', last_consolidation: '2026-09-30T10:00:00+02:00', consolidation_count: -1 },
        { space_id: 'latest', last_consolidation: '2026-09-30T11:00:00Z', description: '<unsafe>' },
    ] });
    await h.ctx.refresh.refresh(); await settle();
    assert.deepEqual(h.elements.dashRecentSpaces.children.map(card => card.dataset.space), ['latest', 'alpha', 'zeta'], 'timestamp descending and stable ID ties');
    assert.match(h.elements.dashRecentSpaces.children[0].innerHTML, /&lt;unsafe&gt;/);
    assert.match(h.elements.dashRecentSpaces.children[1].innerHTML, /Unavailable/);
    assert.match(h.elements.dashRecentSpaces.children[1].innerHTML, /Lifetime/);
    const snapshot = h.elements.dashRecentSpaces.children[0];
    const regionSnapshot = ['dashCardScope', 'dashSpacesEmpty'].map(id => h.elements[id].innerHTML);
    const successStamp = h.elements.dashInventoryFreshness.innerHTML;
    assert.match(regionSnapshot[0], /Latest 3 of 3 consolidated spaces/); assert.match(successStamp, /Updated <time>[^<]+<\/time>/);
    h.setResponse((name, args, previous) => name === 'space_list' ? { status: 'error', message: 'metadata unavailable' } : previous(name, args));
    await assert.rejects(h.ctx.refresh.refresh()); await settle();
    assert.equal(h.elements.dashRecentSpaces.children[0], snapshot);
    assert.deepEqual(['dashCardScope', 'dashSpacesEmpty'].map(id => h.elements[id].innerHTML), regionSnapshot, 'dated metadata regions survive a subsequent error');
    assert.ok(h.elements.dashInventoryFreshness.innerHTML.startsWith(successStamp), 'dated inventory success remains visible');
    assert.match(h.elements.dashInventoryFreshness.innerHTML, /metadata unavailable/);
}
// Empty or never-consolidated inventory has no tiles; the statistics still load.
for (const count of [0, 1, 20]) {
    const h = harness(count); h.renderAnalytics(); await settle();
    assert.equal(h.analytics().length, 1, 'the statistics do not depend on the tiles');
    assert.equal(h.analytics()[0].name, 'space_activity_summary');
    const ops = harness(count); ops.renderOps(); await settle();
    assert.ok(ops.analytics().length >= 2, 'nor do the operations');
}
{
    const h = harness(1, true); h.setInventory({ status: 'ok', spaces: [{ space_id: 'new-space' }] });
    h.render(); await settle();
    assert.match(h.elements.dashSpacesEmpty.innerHTML, /No consolidations yet/);
    const before = h.calls.length;
    await h.tick();
    assert.ok(!h.since(before).includes('space_list'));
}
// Corrupt metadata never invents a first-use story.
{
    const h = harness(1); h.setInventory({ status: 'ok', spaces: [{ space_id: 'space-1', last_consolidation: 'bad-date' }] });
    h.render(); await settle();
    assert.match(h.elements.dashSpacesEmpty.innerHTML, /Consolidation dates unavailable/);
    assert.doesNotMatch(h.elements.dashSpacesEmpty.innerHTML, /No consolidations yet/);
}
// Positive lifetime counters prove prior activity even when no date is supplied.
for (const key of ['consolidation_count', 'total_notes_processed']) {
    for (const date of [undefined, null, '']) {
        const h = harness(1);
        h.setInventory({ status: 'ok', spaces: [{ space_id: 'undated-history', last_consolidation: date, [key]: 3 }] });
        h.render(); await settle();
        assert.match(h.elements.dashSpacesEmpty.innerHTML, /Consolidation dates unavailable/);
        assert.doesNotMatch(h.elements.dashSpacesEmpty.innerHTML, /No consolidations yet/);
        assert.equal(h.elements.dashRecentSpaces.children.length, 0, 'a counter cannot invent a consolidation date');
        h.setInventory({ status: 'ok', spaces: [
            { space_id: 'undated-history', [key]: 3 },
            { space_id: 'dated', last_consolidation: '2026-09-30T08:00:00Z' },
        ] });
        await h.ctx.refresh.refresh();
        assert.match(h.elements.dashCardScope.innerHTML, /1 consolidation date\(s\) unavailable/);
    }
}
{
    const h = harness(1);
    h.setInventory({ status: 'ok', spaces: [{ space_id: 'first-use', last_consolidation: null, consolidation_count: 0, total_notes_processed: 0 }] });
    h.render(); await settle();
    assert.match(h.elements.dashSpacesEmpty.innerHTML, /^<p data-compact>No consolidations yet\.$/, 'one-line empty state');
}
// #699 tiles: uniform labels, no positional highlight; scope stated once.
{
    const h = harness(3); h.render(); await settle();
    const tiles = h.elements.dashRecentSpaces.children;
    assert.equal(tiles.length, 3);
    for (const tile of tiles) {
        assert.match(tile.innerHTML, /<span class="micro-label">Last consolidated<\/span>/);
        assert.doesNotMatch(tile.innerHTML, /Latest consolidation/, 'the first tile is not singled out');
    }
    assert.equal(h.elements.dashCardScope.innerHTML, 'Latest 3 of 3 consolidated spaces');
}

// ═══════════════ Call budget: two analytics calls per cycle (contract §9.3) ═══════════════
{
    const h = harness(3); h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') { // an idle instance: no consolidation or compaction is active
            for (const family of ['consolidation', 'compaction']) answer.families[family].active = { blocked: 0, queued: 0, running: 0 };
        }
        return answer;
    });
    h.renderOps(); await settle();
    assert.deepEqual(h.calls.map(call => call.name), ['space_list', 'space_activity_summary', 'space_activity_operations'], 'idle Operations entry: inventory + two analytics calls');
    assert.deepEqual(h.calls[1].args, { window: '7d', space_ids: '', families: '', outcomes: '', rank_by: 'operations', compare: true });
    assert.deepEqual(h.calls[2].args, { limit: 50, window: '7d' });
    assert.equal(h.elements.dashActive.hidden, true, 'no strip while nothing is active');
    h.ctx.refresh.configure({ enabled: true, intervalSeconds: 15 });
    const before = h.calls.length;
    await h.tick();
    assert.deepEqual(h.since(before), ['space_activity_summary', 'space_activity_operations'], 'an automatic cycle is exactly the two analytics calls');
    assert.ok(h.calls.every(call => !['system_health', 'live_read'].includes(call.name)), 'no service probe and no note read');
    assert.ok(h.storageWrites.every(([key]) => key === 'hivemind.portal.autoRefresh'), 'only the existing refresh preference reaches browser storage: no snapshot, no filter');
}
// The Analytics budget (#1458 Dashboard, relocated by #1459): the summary alone, whatever is active;
// never the list, the active-work lookup or the queues.
{
    const h = harness(3, true); h.renderAnalytics(); await settle();
    assert.deepEqual(h.calls.map(call => call.name), ['space_list', 'space_activity_summary'], 'entry: inventory + summary');
    assert.deepEqual(h.calls[1].args, { window: '7d', space_ids: '', families: '', outcomes: 'succeeded,partial,failed', rank_by: 'operations', compare: true },
        'Analytics defaults to the executed states');
    const before = h.calls.length;
    await h.tick();
    assert.deepEqual(h.since(before), ['space_activity_summary'], 'an automatic cycle is the summary alone');
    h.change('family', 'consolidation'); await settle();
    h.actions['dash-reset'](); await settle();
    assert.ok(h.calls.every(call => !['space_activity_operations', 'bank_consolidation_queues'].includes(call.name)), 'no operations read of any kind on Analytics');
    assert.equal(h.elements.dashActive.innerHTML, '', 'no active-work strip on Analytics');
    assert.equal(h.elements.dashOperations.innerHTML, '', 'no operations table on Analytics');
    assert.equal(h.elements.dashService.innerHTML, '', 'no service diagnostics on Analytics');
    assert.doesNotMatch(h.content.innerHTML, /id="dashOperations"|id="dashService"|id="dashActive"/, 'the Analytics page has no region for them');
    assert.equal(h.ctx.goes, undefined, 'a filter change never leaves Analytics');
    // #1459: Analytics, like Operations, keeps its scope in the link and bounds it to the inventory.
    assert.equal(h.ctx.recorded.at(-1), '/analytics', 'the reset scope is recorded');
    h.actions['dash-space']({ key: 'not-in-inventory' }); await settle();
    await h.ctx.refresh.refresh(); await settle();
    assert.equal(h.calls.filter(call => call.name === 'space_activity_summary').at(-1).args.space_ids, '', 'an unknown space never reaches a read');
}
// Home (#1459) keeps the inventory and nothing else: no statistics, operations or history entry.
{
    const h = harness(3, true); h.render(); await settle();
    assert.deepEqual(h.calls.map(call => call.name), ['space_list'], 'entry: inventory only');
    const before = h.calls.length;
    await h.tick();
    assert.deepEqual(h.since(before), [], 'an automatic cycle reads nothing on Home');
    assert.ok(h.calls.every(call => !ANALYTICS.includes(call.name) && call.name !== 'bank_consolidation_queues'), 'no analytics or queue read of any kind on Home');
    for (const id of ['dashActive', 'dashOperations', 'dashService', 'dashKpis']) assert.equal(h.elements[id].innerHTML, '', `${id} is not painted on Home`);
    assert.doesNotMatch(h.content.innerHTML, /id="dashOperations"|id="dashService"|id="dashActive"|id="dashKpis"|id="dashFilters"/, 'the Home page has no statistics region');
    h.actions['dash-window']({ window: '24h' }); h.actions['dash-reset'](); await settle();
    assert.deepEqual(h.ctx.recorded || [], [], 'Home never writes a history entry, whatever action reaches it');
    assert.equal(h.ctx.goes, undefined);
}
// Analytics (#1459) reads its scope from the link, like Operations, and reports what it cannot apply.
{
    const h = harness(2); h.renderAnalytics('?window=24h&family=compaction&origin=manual'); await settle();
    const summary = h.calls.find(call => call.name === 'space_activity_summary').args;
    assert.equal(summary.window, '24h'); assert.equal(summary.families, 'compaction');
    assert.match(h.elements.opsNotices.innerHTML, /<p /, 'an Operations-only key of the link is reported, not silently applied');
}

// ═══════════════ Active work: one bounded lookup, tiles only from live payloads (#779, #651) ═══════════════
{
    const h = harness(2); h.renderOps(); await settle();
    const active = h.calls.find(call => call.name === 'space_activity_operations' && String(call.args.outcomes || '').includes('running'));
    assert.deepEqual(active.args, { window: '24h', families: 'consolidation,compaction', outcomes: 'blocked,queued,running', limit: 100 });
    const queue = h.calls.find(call => call.name === 'bank_consolidation_queues');
    assert.equal(queue.args.space_ids, 'acme-webapp,billing-api,design-system,docs-portal,infra', 'only the spaces that have active work, once each');
    assert.equal(h.elements.dashActive.hidden, false);
    const strip = h.elements.dashActive.innerHTML;
    assert.match(strip, /Active work/, 'a manual compaction is active work too');
    assert.match(strip, /consol-tile-grid/, 'the shared #779 tiles draw the running consolidation');
    assert.match(strip, /data-action="dash-job" data-job-id="job-live-698" data-space="billing-api"/);
    assert.match(strip, /compact-live-698/);
    assert.match(strip, /2 running · 0 queued|\d+ running · \d+ queued/);
    h.actions['dash-job']({ space: 'billing-api', jobId: 'job-live-698' });
    assert.equal(h.elements.adminModal.style.display, 'flex', 'Details opens the job snapshot');
    assert.match(h.elements.adminModal.body, /Open Consolidation/);
    // A failed live read keeps the last snapshot and says so; the statistics stay.
    h.setResponse((name, args, previous) => name === 'bank_consolidation_queues' ? { status: 'error', message: 'queues unavailable' } : previous(name, args));
    await h.ctx.refresh.refresh(); await settle();
    assert.match(h.elements.dashActive.innerHTML, /Live job detail could not be refreshed/);
    assert.match(h.elements.dashActive.innerHTML, /job-live-698/, 'the last live snapshot is retained');
    assert.match(h.elements.dashOperations.innerHTML, /dash-ops-table/, 'the operations table is unaffected');
    assert.match(h.elements.dashService.innerHTML, /Service diagnostics/, 'and so are the service diagnostics');
    assert.match(h.elements.dashScope.innerHTML, /Updated/, 'and the dated scope line');
    // No active work in the summary: no extra read and the strip disappears.
    h.elements.adminModal.style.display = 'none';
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') for (const family of ['consolidation', 'compaction']) answer.families[family].active = { blocked: 0, queued: 0, running: 0 };
        return answer;
    });
    const index = h.calls.length;
    await h.ctx.refresh.refresh(); await settle();
    assert.deepEqual(h.since(index), ['space_list', 'space_activity_summary', 'space_activity_operations']);
    assert.equal(h.elements.dashActive.hidden, true);
}
// An open job inspector keeps its space in the live read until it shows the terminal result (#651).
{
    const h = harness(2); h.renderOps(); await settle();
    h.actions['dash-job']({ space: 'billing-api', jobId: 'job-live-698' });
    assert.match(h.elements.dashJobSnapshot.innerHTML, /24\/61/);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') for (const family of ['consolidation', 'compaction']) answer.families[family].active = { blocked: 0, queued: 0, running: 0 };
        if (name === 'bank_consolidation_queues') answer.lanes = answer.lanes.map(lane => ({ ...lane, running_job: null, latest_jobs: [{ job_id: 'job-live-698', space_id: lane.space_id, status: 'succeeded', finished_at: '2026-10-12T10:06:00Z', result: { notes_total: 61, notes_processed: 61 } }] }));
        return answer;
    });
    const before = h.calls.length;
    await h.ctx.refresh.refresh(); await settle();
    const queue = h.calls.slice(before).find(call => call.name === 'bank_consolidation_queues');
    assert.equal(queue.args.space_ids, 'billing-api', 'only the inspected space is read once the summary shows no active work');
    assert.ok(!h.calls.slice(before).some(call => call.name === 'space_activity_operations' && String(call.args.outcomes || '').includes('running')), 'no active lookup without active work');
    assert.match(h.elements.dashJobSnapshot.innerHTML, /Notes processed/, 'the inspector reaches the terminal result');
    assert.equal(h.elements.dashActive.hidden, true, 'a finished job is not an active card');
    h.elements.adminModal.style.display = 'none';
    const index = h.calls.length;
    await h.ctx.refresh.refresh(); await settle();
    assert.ok(!h.since(index).includes('bank_consolidation_queues'), 'a closed inspector no longer costs a read');
}
// Bounded scope: more than twelve spaces with active work are counted, never queried.
{
    const h = harness(1);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_operations' && String(args.outcomes || '').includes('running')) {
            answer.rows = Array.from({ length: 15 }, (_, i) => ({ ...answer.rows[0], space_id: `busy-${String(i).padStart(2, '0')}`, op_id: `op-${i}`, state: 'running', family: 'consolidation' }));
        }
        if (name === 'bank_consolidation_queues') {
            answer.lanes = answer.lanes.map(lane => ({ ...lane, running_job: { job_id: `job-${lane.space_id}`, space_id: lane.space_id, status: 'running', started_at: '2026-10-12T10:00:00Z' } }));
        }
        return answer;
    });
    h.renderOps(); await settle();
    const queue = h.calls.find(call => call.name === 'bank_consolidation_queues');
    assert.equal(queue.args.space_ids.split(',').length, 12);
    assert.equal((h.elements.dashActive.innerHTML.match(/<article class="dash-job-card/g) || []).length, 6, 'at most six cards are drawn');
    assert.match(h.elements.dashActive.innerHTML, /9 more active jobs? or spaces? not shown/, 'six cards are drawn; the six others of the twelve and the three further spaces are counted');
}
// Server overreturn never expands the explicitly requested live scope.
{
    const h = harness(1);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'bank_consolidation_queues') answer.lanes.push({ space_id: 'outside-scope', lane_state: 'running', running_job: { job_id: 'outside-job', space_id: 'outside-scope', status: 'running' }, latest_jobs: [] });
        return answer;
    });
    h.renderOps(); await settle();
    assert.doesNotMatch(h.elements.dashActive.innerHTML, /outside-scope|outside-job/, 'an overreturned lane is excluded');
    h.actions['dash-job']({ space: 'outside-scope', jobId: 'outside-job' });
    assert.equal(h.elements.adminModal.style.display, 'none', 'the inspector has no overreturned job snapshot');
}
// The strip follows the filters: a result or family filter that excludes active work hides it.
{
    const h = harness(1); h.renderOps(); await settle();
    assert.equal(h.elements.dashActive.hidden, false);
    h.change('outcome', 'failed'); await settle();
    assert.equal(h.elements.dashActive.hidden, true);
    h.change('outcome', ''); h.change('family', 'long_document'); await settle();
    assert.equal(h.elements.dashActive.hidden, true, 'active work of other families is not shown under a LONG filter');
}

// ═══════════════ Filters, drill-down, pagination ═══════════════
{
    const h = harness(3); h.renderOps(); await settle();
    assert.deepEqual(h.ctx.recorded || [], [], 'entering a route records nothing: the router already holds its entry');
    let index = h.calls.length;
    h.change('family', 'consolidation'); await settle();
    assert.deepEqual(h.ctx.recorded, ['/operator/operations?family=consolidation'], 'a filter change records the canonical path');
    assert.ok(!h.since(index).includes('space_list'), 'a filter change never re-reads the inventory');
    const summary = h.calls.slice(index).find(call => call.name === 'space_activity_summary');
    assert.equal(summary.args.families, 'consolidation');
    const page = h.calls.slice(index).find(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
    assert.equal(page.args.families, 'consolidation');
    assert.match(h.elements.dashFilters.innerHTML, /<option value="consolidation" selected>Consolidations<\/option>/);
    assert.match(h.elements.dashScope.innerHTML, /Consolidations/);

    // Period, space, result and reset.
    index = h.calls.length;
    h.actions['dash-window']({ window: '24h' }); await settle();
    assert.equal(h.calls.slice(index).find(call => call.name === 'space_activity_summary').args.window, '24h');
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?window=24h&family=consolidation');
    h.actions['dash-space']({ key: 'billing-api' }); await settle();
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api&window=24h&family=consolidation');
    assert.equal(h.calls.at(-1).args.space_ids === 'billing-api' || h.analytics().some(call => call.args.space_ids === 'billing-api'), true);
    assert.match(h.elements.dashFilters.innerHTML, /billing-api/);
    h.actions['dash-space']({ key: '../etc' }); await settle();
    assert.doesNotMatch(h.elements.dashScope.innerHTML, /etc/, 'a hostile space key is ignored');
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?window=24h&family=consolidation', 'a hostile space never reaches the link');
    assert.ok(h.ctx.recorded.every(path => !path.includes('etc')));
    const recorded = h.ctx.recorded.length;
    h.actions['dash-window']({ window: '24h' }); await settle();
    assert.equal(h.ctx.recorded.length, recorded, 'a change that changes nothing records nothing');
    h.actions['dash-outcome']({ family: 'compaction', outcome: 'failed' }); await settle();
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?window=24h&family=compaction&outcome=failed');
    assert.match(h.elements.dashScope.innerHTML, /Compactions/);
    assert.match(h.elements.dashScope.innerHTML, /Failed only/);
    index = h.calls.length;
    h.actions['dash-reset'](); await settle();
    const reset = h.calls.slice(index).find(call => call.name === 'space_activity_summary');
    assert.deepEqual(reset.args, { window: '7d', space_ids: '', families: '', outcomes: '', rank_by: 'operations', compare: true });
    assert.equal(h.calls.slice(index).filter(call => call.name === 'space_activity_summary').length, 1, 'one cycle per change of scope');
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations', 'Reset records the bare path');
    assert.equal(h.ctx.goes, undefined, 'recording never navigates');
    assert.match(h.elements.dashFilters.innerHTML, /aria-label="Operations filters"/);
    assert.match(h.elements.dashFilters.innerHTML, /dash-reset" data-action="dash-reset" data-focus-key="reset" disabled/, 'Reset is disabled when the whole scope is pristine');
    h.actions['dash-window']({ window: '24h' });
    assert.doesNotMatch(h.elements.dashFilters.innerHTML, /data-focus-key="reset" disabled/, 'and enabled otherwise');
}
// Analytics drill-downs (#1458 Dashboard, relocated by #1459) open Operations with the exact scope;
// executed-state charts hand off their executed population unless a result filter is chosen.
{
    const h = harness(1); h.renderAnalytics(); await settle();
    const M = h.ctx.PortalDashboardModel;
    const bucket = (from, to) => ({ from, to, label: 'x' });
    const executed = { ...M.defaultFilters(), outcome: 'executed' };
    const go = async (action, data) => {
        const before = (h.ctx.goes || []).length, recorded = h.ctx.recorded.length;
        h.actions[action](data); await settle();
        const goes = h.ctx.goes || [];
        assert.equal(h.ctx.recorded.length, recorded, 'a hand-off is a navigation, not a recorded scope change');
        return { count: goes.length - before, path: goes.at(-1) };
    };
    // #2118: a drill-down opens the Activity tab of its space. Without a known space it goes nowhere:
    // there is no deployment-wide Operations page to fall back to.
    let result = await go('dash-bucket', { index: '3' });
    assert.equal(result.count, 0, 'an unscoped bucket opens nothing');
    result = await go('dash-bin', { family: 'consolidation', bin: '3' });
    assert.equal(result.count, 0, 'an unscoped bin opens nothing');
    result = await go('dash-inspect', { family: 'compaction' });
    assert.equal(result.count, 0, 'an unscoped Inspect opens nothing');
    result = await go('dash-cell', { space: 'billing-api', index: '2' });
    assert.equal(result.count, 1);
    assert.equal(result.path, '/spaces/billing-api/activity', 'a matrix cell names its space');
    assert.equal(result.path, M.activityHandoff(executed, { space: 'billing-api', range: bucket('2026-10-08T00:00:00.000Z', '2026-10-09T00:00:00.000Z') }), 'the exact hand-off of the model');
    result = await go('dash-analytics-drill', { space: 'billing-api', family: 'long_document' });
    assert.equal(result.path, '/spaces/billing-api/activity?source=documents&family=indexing', 'LONG documents open Documents indexing');
    result = await go('dash-analytics-day', { from: '2026-10-08T00:00:00.000Z', to: '2026-10-09T00:00:00.000Z', family: 'long_archive', space: 'billing-api' });
    assert.equal(result.path, '/spaces/billing-api/activity?family=capture', 'a day row carries its space and family');
    // The page space scopes every drill-down; the patch wins where both name a field.
    h.actions['dash-space']({ key: 'docs-portal' }); await settle();
    result = await go('dash-inspect', { family: 'compaction' });
    assert.equal(result.path, '/spaces/docs-portal/activity?family=compaction');
    result = await go('dash-bucket', { index: '3' });
    assert.equal(result.path, '/spaces/docs-portal/activity');
    result = await go('dash-bin', { family: 'consolidation', bin: '3' });
    assert.equal(result.path, '/spaces/docs-portal/activity?family=consolidation');
    result = await go('dash-cell', { space: 'billing-api', index: '2' });
    assert.equal(result.path, '/spaces/billing-api/activity', 'the cell space replaces the page space');
    // Hostile or unusable arguments navigate nowhere.
    const goes = (h.ctx.goes || []).length;
    for (const [action, data] of [['dash-bucket', { index: 'x' }], ['dash-bucket', { index: '999' }], ['dash-cell', { space: '../x', index: '1' }], ['dash-cell', { space: 'billing-api', index: '-1' }],
        ['dash-bin', { family: 'short', bin: '1' }], ['dash-bin', { family: 'nope', bin: '1' }], ['dash-bin', { family: 'consolidation', bin: '99' }], ['dash-inspect', { family: 'short' }], ['dash-inspect', {}]]) {
        h.actions[action](data); await settle();
    }
    assert.equal((h.ctx.goes || []).length, goes, 'invalid drill-downs do not navigate');
    // Nothing is read, recorded or marked in place.
    assert.ok(h.calls.every(call => !['space_activity_operations', 'bank_consolidation_queues'].includes(call.name)));
    assert.doesNotMatch(h.elements.analyticsPanels.innerHTML, /is-selected/);
    // The table-only action belongs to Operations.
    const recorded = h.ctx.recorded.length;
    h.actions['dash-clear-table']({ field: 'range' }); await settle();
    assert.equal((h.ctx.goes || []).length, goes);
    assert.equal(h.ctx.recorded.length, recorded);
    assert.ok(h.calls.every(call => call.name !== 'space_activity_operations'), 'and reads no table');
    assert.doesNotMatch(h.content.innerHTML, /dashStartConsolidationBtn/, 'the launcher is a Home control');
    // Home (#1459) has no statistics, so no drill-down; its consolidation launcher is untouched.
    const home = harness(1); home.render(); await settle();
    const homeGoes = (home.ctx.goes || []).length;
    for (const [action, data] of [['dash-bucket', { index: '3' }], ['dash-cell', { space: 'billing-api', index: '2' }], ['dash-bin', { family: 'consolidation', bin: '3' }]]) {
        home.actions[action](data); await settle();
    }
    assert.equal((home.ctx.goes || []).length, homeGoes, 'without a summary Home hands nothing off');
    assert.match(home.content.innerHTML, /id="dashStartConsolidationBtn" data-action="dash-start-consolidation"/);
    home.actions['dash-start-consolidation'](); assert.ok(home.ctx.launch, 'Start a consolidation still opens the launcher');
    home.ctx.launch.onSubmitted({ space_id: 'space-1' });
    assert.equal(home.ctx.went, '/spaces/space-1/consolidation');
    const operations = harness(1); operations.renderOps(); await settle();
    assert.doesNotMatch(operations.content.innerHTML, /dashStartConsolidationBtn/, 'the launcher is a Home control');
}
// A hand-off lands on Operations with exactly the scope the Dashboard used to apply to its table.
{
    const open = async query => {
        const h = harness(1);
        h.setInventory({ status: 'ok', spaces: [{ space_id: 'billing-api', last_consolidation: '2026-09-30T08:00:00Z' }, { space_id: 'docs-portal' }] });
        h.renderOps(query); await settle();
        return { h, table: h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running')) };
    };
    const first = async query => (await open(query)).table[0].args;
    let args = await first('?from=2026-10-09T00%3A00%3A00.000Z&to=2026-10-10T00%3A00%3A00.000Z');
    assert.equal(args.window, undefined);
    assert.equal(args.from_time, '2026-10-09T00:00:00.000Z');
    assert.equal(args.to_time, '2026-10-10T00:00:00.000Z');
    assert.equal(args.space_ids, undefined);
    args = await first('?space=billing-api&from=2026-10-08T00%3A00%3A00.000Z&to=2026-10-09T00%3A00%3A00.000Z');
    assert.equal(args.space_ids, 'billing-api'); assert.equal(args.from_time, '2026-10-08T00:00:00.000Z');
    args = await first('?family=consolidation&min=120&max=300');
    assert.equal(args.families, 'consolidation'); assert.equal(args.min_duration_s, 120);
    assert.ok(args.max_duration_s > 299.99 && args.max_duration_s <= 300);
    args = await first('?family=consolidation&min=3600');
    assert.equal(args.min_duration_s, 3600); assert.equal(args.max_duration_s, undefined, 'the last bin is open-ended');
    args = await first('?family=compaction'); assert.equal(args.families, 'compaction');
    // Chips of the table scope come from the link; clearing one narrows nothing else and is recorded.
    const { h, table } = await open('?space=billing-api&from=2026-10-08T00%3A00%3A00.000Z&to=2026-10-09T00%3A00%3A00.000Z&min=120&max=300');
    assert.match(h.elements.dashOperations.innerHTML, /dash-chip/);
    assert.ok(table.length >= 1);
    const tableCalls = () => h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
    const summaries = h.analytics().filter(call => call.name === 'space_activity_summary').length;
    h.actions['dash-clear-table']({ field: 'range' }); await settle();
    assert.equal(tableCalls().at(-1).args.window, '7d', 'clearing the range restores the period');
    assert.equal(tableCalls().at(-1).args.space_ids, 'billing-api');
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api&min=120&max=300');
    h.actions['dash-clear-table']({ field: 'duration' }); await settle();
    assert.equal(tableCalls().at(-1).args.min_duration_s, undefined); assert.equal(tableCalls().at(-1).args.max_duration_s, undefined);
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api');
    const recorded = h.ctx.recorded.length;
    h.actions['dash-clear-table']({ field: 'bogus' }); await settle();
    assert.equal(h.ctx.recorded.length, recorded, 'an unknown field changes nothing');
    assert.equal(h.analytics().filter(call => call.name === 'space_activity_summary').length, summaries, 'clearing a table chip never re-reads the summary');
    const before = tableCalls().length;
    h.change('origin', 'manual'); await settle();
    assert.equal(tableCalls().at(-1).args.origin, 'manual'); assert.equal(tableCalls().length, before + 1);
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api&origin=manual');
    h.change('limit', '25'); await settle();
    assert.equal(tableCalls().at(-1).args.limit, 25);
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api&origin=manual&limit=25');
    h.change('limit', '7'); await settle();
    assert.equal(tableCalls().at(-1).args.limit, 50, 'an unknown page size falls back to the default');
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?space=billing-api&origin=manual', 'and the default size is not written to the link');
    assert.ok(h.analytics().filter(call => call.name === 'space_activity_summary').length === summaries, 'table controls never re-read the summary');
    assert.equal(h.ctx.goes, undefined);
}
// A SHORT-only filter has no operations to list: the table says so and reads nothing.
{
    const h = harness(1); h.renderOps(); await settle();
    const before = h.calls.length;
    h.change('family', 'short'); await settle();
    assert.ok(!h.calls.slice(before).some(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running')));
    assert.match(h.elements.dashOperations.innerHTML, /SHORT admissions are not operations/);
    h.change('family', 'consolidation'); await settle();
    assert.ok(h.calls.some(call => call.name === 'space_activity_operations' && call.args.families === 'consolidation'), 'a family that lists operations lifts the limit');
    // A link may open the destination already narrowed to SHORT: nothing is listed and nothing is read for the table.
    const link = harness(1); link.renderOps('?family=short'); await settle();
    assert.match(link.elements.dashOperations.innerHTML, /SHORT admissions are not operations/);
    assert.ok(!link.calls.some(call => call.name === 'space_activity_operations'), 'no operations read at all for a SHORT-only link');
}
// Cursor stack: older/newer reuse the stored cursors; a refused cursor falls back to page one.
{
    const h = harness(1); h.renderOps(); await settle();
    const tableCalls = () => h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
    assert.match(h.elements.dashOperations.innerHTML, /data-action="dash-newer"[^>]* disabled/);
    h.actions['dash-older'](); await settle();
    assert.equal(tableCalls().at(-1).args.cursor, 'cursor-admin-7d-page-2');
    assert.match(h.elements.dashOperations.innerHTML, /Page 2/);
    h.actions['dash-newer'](); await settle();
    assert.equal(tableCalls().at(-1).args.cursor, undefined);
    assert.match(h.elements.dashOperations.innerHTML, /Page 1/);
    h.actions['dash-older'](); await settle();
    h.setResponse((name, args, previous) => name === 'space_activity_operations' && args.cursor ? { status: 'error', code: 'cursor_invalid', message: 'The cursor is invalid or no longer applies' } : previous(name, args));
    h.actions['dash-older'](); await settle();
    assert.equal(tableCalls().at(-1).args.cursor, undefined, 'a refused cursor restarts from the first page');
    assert.match(h.elements.dashOperations.innerHTML, /Page 1/);
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /The cursor is invalid/, 'no error wall');
    // A filter change drops the cursor stack.
    h.setResponse((name, args, previous) => previous(name, args));
    h.actions['dash-older'](); await settle();
    h.change('family', 'consolidation'); await settle();
    assert.equal(tableCalls().at(-1).args.cursor, undefined);
    assert.match(h.elements.dashOperations.innerHTML, /Page 1/);
}
// An automatic cycle leaves page two where it is; an explicit Refresh restarts the table at page one.
{
    const h = harness(1, true); h.renderOps(); await settle();
    const tableCalls = () => h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
    h.actions['dash-older'](); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /Page 2/);
    const before = tableCalls().length;
    await h.fire(h.pending()[0]); await settle();
    assert.equal(tableCalls().length, before, 'a timer does not reload the table while it is past page one');
    assert.match(h.elements.dashOperations.innerHTML, /Page 2/);
    let releaseRefresh;
    h.setResponse((name, args, previous) => name === 'space_activity_operations' && !String(args.outcomes || '').includes('running') && releaseRefresh === undefined
        ? new Promise(resolve => { releaseRefresh = () => resolve(previous(name, args)); }) : previous(name, args));
    const refreshing = h.ctx.refresh.refresh(); await settle();
    assert.ok(releaseRefresh, 'the explicit Refresh reads the table');
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /Page 2|dash-ops-table/, 'page two is not kept while page one is read');
    releaseRefresh(); await refreshing; await settle();
    assert.match(h.elements.dashOperations.innerHTML, /Page 1/);
    assert.equal(tableCalls().at(-1).args.cursor, undefined, 'an explicit Refresh restarts from the first page');
}
// A change of scope that joins an automatic cycle in flight drops the table of the old scope at once, and a page read of the old scope
// that answers late paints nothing; the table restarts at page one and keeps following the cycles.
{
    const h = harness(1, true); h.renderOps(); await settle();
    const tableCalls = () => h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
    h.actions['dash-older'](); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /Page 2/);
    let releaseSummary, releasePage;
    h.setResponse((name, args, previous) => {
        if (name === 'space_activity_summary' && releaseSummary === undefined) return new Promise(resolve => { releaseSummary = () => resolve(previous(name, args)); });
        if (name === 'space_activity_operations' && args.cursor === 'cursor-admin-7d-page-3' && releasePage === undefined) return new Promise(resolve => { releasePage = () => resolve(previous(name, args)); });
        return previous(name, args);
    });
    h.fire(h.pending()[0]); await settle();
    assert.ok(releaseSummary, 'an automatic cycle is in flight');
    h.actions['dash-older'](); await settle();
    assert.ok(releasePage, 'page three is being read');
    h.change('family', 'consolidation');
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /Page [23]|dash-ops-table/, 'the old table leaves at once');
    releasePage(); await settle();
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /Page [23]|dash-ops-table/, 'a late page of the old scope paints nothing');
    releaseSummary(); await settle();
    assert.equal(tableCalls().at(-1).args.families, 'consolidation'); assert.equal(tableCalls().at(-1).args.cursor, undefined);
    assert.match(h.elements.dashOperations.innerHTML, /Page 1/); assert.doesNotMatch(h.elements.dashOperations.innerHTML, /Page [23]/);
    h.actions['dash-older'](); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /Page 2/, 'the new scope pages from its own first page');
}
// One Analytics chart panel, up to the next one (#1539 R1: assert healthy charts, not any wrapper).
function analyticsPanel(h, id) {
    const html = h.elements.analyticsPanels.innerHTML;
    const start = html.indexOf(`data-panel="analytics-${id}"`);
    assert.ok(start >= 0, `analytics panel ${id} is painted`);
    const next = html.indexOf('data-panel="analytics-', start + 1);
    return html.slice(start, next < 0 ? undefined : next);
}
// A summary whose series or KPI section failed server-side still paints the healthy Analytics panels
// (#1459), on entry and on refresh; the failed part is named or unavailable, never zero.
for (const section of ['series', 'kpis']) {
    const failing = (name, previous, args) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') { answer[section] = null; answer.status = 'partial'; answer.errors = [{ section, code: 'section_failed' }]; }
        return answer;
    };
    // The ranking and matrix stay whichever section failed (#1539 R2: the original loop checked both).
    const rankingHealthy = view => /id="dashRanking">(?:(?!id="dashMatrix")[\s\S])*dash-rank/.test(analyticsPanel(view, 'ranking'))
        && /id="dashMatrix"[\s\S]*dash-matrix/.test(analyticsPanel(view, 'ranking'));
    const painted = view => rankingHealthy(view) && (section === 'series'
        ? /could not be built \(section_failed\)/.test(analyticsPanel(view, 'operations')) && /dash-kpi-value">983</.test(view.elements.dashKpis.innerHTML)
        : /aria-label="Notes received: —"/.test(view.elements.dashKpis.innerHTML) && !/could not be built/.test(view.elements.analyticsPanels.innerHTML)
            && /id="dashTimeline"[\s\S]*dash-timeline/.test(analyticsPanel(view, 'operations')));
    const h = harness(1); h.setResponse((name, args, previous) => failing(name, previous, args));
    h.renderAnalytics(); await settle();
    assert.doesNotMatch(h.elements.dashNotice.innerHTML, /unexpected shape/, `${section} failed: no global failure`);
    assert.ok(painted(h), `${section} failed: only its own part is unavailable`);
    assert.doesNotMatch(h.elements.dashKpis.innerHTML, /dash-kpi-value">0</, 'a failed section never reads as zero');
    // Refresh: the healthy panels of the new answer replace the old ones.
    const h2 = harness(1); h2.renderAnalytics(); await settle();
    assert.match(h2.elements.dashKpis.innerHTML, /dash-kpi-value">983</);
    h2.setResponse((name, args, previous) => failing(name, previous, args));
    h2.actions['dash-retry'] ? h2.actions['dash-retry']() : h2.ctx.refresh.refresh(); await settle();
    assert.ok(painted(h2), 'the refreshed answer is shown, not the old summary');
    assert.equal(h2.elements.dashScope.innerHTML.includes('Not updated'), false);
}
// Operation detail: escaped fields, the existing places that explain the operation, no write link when read-only.
{
    const h = harness(1);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_operations' && !String(args.outcomes || '').includes('running')) {
            answer.rows[0] = { ...answer.rows[0], family: 'consolidation', space_id: 'billing-api', op_id: '<img src=x>', requested_by: '<b>x</b>', state: 'failed', error: 'consolidation_failed', measures: { notes_total: 8, notes_processed: 0, bogus: 1 } };
        }
        return answer;
    });
    h.renderOps(); await settle();
    h.actions['dash-op']({ index: '0' });
    const body = h.elements.adminModal.body;
    assert.match(body, /&lt;img src=x&gt;/); assert.match(body, /&lt;b&gt;x&lt;\/b&gt;/);
    assert.doesNotMatch(body, /<img src=x>/);
    assert.match(body, /Consolidation failed/); assert.match(body, /Notes selected/); assert.doesNotMatch(body, /bogus/, 'unknown measures are not drawn');
    assert.match(body, /data-route="\/spaces\/billing-api\/consolidation"/);
    h.actions['dash-go']({ route: '/spaces/billing-api/consolidation' });
    assert.equal(h.ctx.went, '/spaces/billing-api/consolidation'); assert.equal(h.ctx.closed, 1);
    h.ctx.went = null;
    h.actions['dash-go']({ route: '/spaces/../../etc' });
    h.actions['dash-go']({ route: 'javascript:alert(1)' });
    assert.equal(h.ctx.went, null, 'only known space routes are followed');
    h.setIdentity({ permissions: ['read'], client_name: 'Reader' });
    h.ctx.AdminRouter.epoch++; h.ctx.refresh.beginSession(); h.renderOps(); await settle();
    h.actions['dash-op']({ index: '0' });
    assert.doesNotMatch(h.elements.adminModal.body, /Open Consolidation/, 'a read-only session has no Consolidation link');
    assert.match(h.elements.adminModal.body, /Open space/);
}

// ═══════════════ Ownership: late responses, stale data, sessions ═══════════════
// A late answer of an old filter never paints over the newer one.
{
    const h = harness(1); h.renderAnalytics(); await settle();
    const gates = [];
    h.setResponse((name, args, previous) => {
        if (name !== 'space_activity_summary') return previous(name, args);
        return new Promise(resolve => gates.push({ families: args.families, release: () => {
            const answer = previous(name, args);
            answer.coverage.collection_started_at = args.families === 'consolidation' ? '2026-01-01T12:00:00Z' : '2026-01-02T12:00:00Z'; // names the request this answer belongs to
            resolve(answer);
        } }));
    });
    h.change('family', 'consolidation'); await settle();
    h.change('family', 'compaction'); await settle();
    assert.deepEqual(gates.map(gate => gate.families), ['consolidation'], 'the old read is in flight; the new scope waits for the single flight');
    gates.shift().release(); await settle();
    assert.deepEqual(gates.map(gate => gate.families), ['compaction'], 'the superseded answer paints nothing and the newest scope is then read');
    assert.equal(h.elements.dashKpis.innerHTML, '', 'nothing of the superseded scope is on screen');
    assert.doesNotMatch(h.elements.dashCoverage.innerHTML, /2026-01-01/);
    gates.shift().release(); await settle();
    assert.match(h.elements.dashKpis.innerHTML, /dash-kpi/);
    assert.match(h.elements.dashCoverage.innerHTML, /Collected since 2026-01-02/, 'only the newest answer is drawn');
    assert.match(h.elements.dashScope.innerHTML, /Compactions/);
}
// A new scope never shows the previous scope's rows while its own page loads.
{
    const h = harness(1); h.renderOps(); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /<td>Consolidation<\/td>/);
    let release;
    h.setResponse((name, args, previous) => name === 'space_activity_operations' && !String(args.outcomes || '').includes('running')
        ? new Promise(resolve => { release = () => resolve(previous(name, args)); }) : previous(name, args));
    h.change('family', 'compaction'); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /Loading operations/);
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /dash-ops-table/, 'rows of the previous scope are gone');
    release(); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /dash-ops-table/);
}
// A late page of an old table scope never paints over the newer one.
{
    const h = harness(1); h.renderOps('?family=consolidation'); await settle();
    const gates = [];
    h.setResponse((name, args, previous) => {
        if (name !== 'space_activity_operations' || String(args.outcomes || '').includes('running')) return previous(name, args);
        return new Promise(resolve => gates.push({ families: args.origin === 'manual' ? 'consolidation' : 'compaction', release: () => { const page = previous(name, args); page.rows = page.rows.slice(0, 1).map(row => ({ ...row, family: args.origin === 'manual' ? 'consolidation' : 'compaction' })); resolve(page); } }));
    });
    h.change('origin', 'manual'); await settle();
    h.change('origin', 'automatic'); await settle();
    assert.deepEqual(gates.map(gate => gate.families), ['consolidation', 'compaction']);
    gates[1].release(); await settle();
    assert.match(h.elements.dashOperations.innerHTML, /<td>Compaction<\/td>/);
    gates[0].release(); await settle();
    assert.doesNotMatch(h.elements.dashOperations.innerHTML, /<td>Consolidation<\/td>/, 'the superseded page is dropped');
    assert.match(h.elements.dashOperations.innerHTML, /<td>Compaction<\/td>/, 'the newest page stays');
}
// A failed refresh keeps the last data of the same filters, labelled; another scope never shows stale figures.
{
    const h = harness(1, true); h.renderAnalytics(); await settle();
    const kpis = h.elements.dashKpis.innerHTML;
    h.setResponse((name, args, previous) => name === 'space_activity_summary' ? { status: 'error', code: 'internal', message: 'boom' } : previous(name, args));
    await h.tick();
    assert.equal(h.elements.dashKpis.innerHTML, kpis, 'the last figures stay');
    assert.match(h.elements.dashScope.innerHTML, /Refresh failed: showing the last data/);
    assert.equal(h.pending()[0].ms, 30000, 'the failure enters the shared backoff');
    h.change('family', 'consolidation'); await settle();
    assert.equal(h.elements.dashKpis.innerHTML, '', 'figures of another scope are never shown under these filters');
    assert.match(h.elements.dashNotice.innerHTML, /Retry/);
}
// Disabled, warming and unreadable analytics: one honest notice on Analytics (#1459); Home, which no longer
// reads the summary, keeps its tiles and shows no statistics notice.
for (const [answer, pattern] of [
    [{ status: 'disabled', as_of: 'x' }, /disabled on this instance/i],
    [{ status: 'unavailable', reason: 'index_warming' }, /warming up/i],
    [{ status: 'unavailable', reason: 'not_started' }, /has not started/i],
    [{ status: 'ok', as_of: 'x', window: { buckets: [] } }, /unexpected shape/i],
]) {
    const h = harness(2);
    h.setResponse((name, args, previous) => name === 'space_activity_summary' ? answer : previous(name, args));
    h.renderAnalytics(); await settle();
    assert.match(h.elements.dashNotice.innerHTML, pattern);
    assert.equal(h.elements.dashKpis.innerHTML, '');
    assert.equal(h.elements.analyticsPanels.innerHTML, '', 'no chart without a summary');
    assert.equal(h.elements.dashActive.hidden, true, 'no live strip without a summary');
    const home = harness(2);
    home.setResponse((name, args, previous) => name === 'space_activity_summary' ? answer : previous(name, args));
    home.render(); await settle();
    assert.equal(home.elements.dashRecentSpaces.children.length, 2, 'the space tiles do not depend on the summary');
    assert.doesNotMatch(home.elements.dashNotice.innerHTML, pattern, 'Home states nothing about a summary it does not read');
    const ops = harness(2);
    ops.setResponse((name, args, previous) => name === 'space_activity_summary' ? answer : previous(name, args));
    ops.renderOps(); await settle();
    assert.match(ops.elements.dashNotice.innerHTML, pattern);
    assert.equal(ops.elements.dashActive.hidden, true, 'no live strip without a summary');
    assert.match(ops.elements.dashOperations.innerHTML, /dash-ops-table/, 'a local failure never empties the table');
    assert.ok(!ops.calls.some(call => call.name === 'bank_consolidation_queues'), 'and reads no queue');
}
// A section that failed server-side is named; the other panels stay.
{
    const h = harness(1);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') { answer.ranking = null; answer.status = 'partial'; answer.errors = [{ section: 'ranking', code: 'section_failed' }]; }
        return answer;
    });
    h.renderAnalytics(); await settle();
    assert.match(analyticsPanel(h, 'ranking'), /could not be built \(section_failed\)/, 'the failed section is named in its own panel');
    assert.match(h.elements.dashKpis.innerHTML, /dash-kpi/);
    assert.doesNotMatch(analyticsPanel(h, 'operations'), /could not be built/);
    assert.match(analyticsPanel(h, 'operations'), /id="dashTimeline"[\s\S]*dash-timeline/, 'the healthy timeline stays');
}
// A panel that throws degrades alone.
{
    const h = harness(1);
    h.setResponse((name, args, previous) => {
        const answer = previous(name, args);
        if (name === 'space_activity_summary') answer.distributions = { consolidation: { execution_s: 5, wait_s: 5, histogram: { counts: 'x', edges_s: 3 } } };
        return answer;
    });
    h.renderAnalytics(); await settle();
    assert.match(h.elements.dashKpis.innerHTML, /dash-kpi/);
    assert.match(analyticsPanel(h, 'ranking'), /id="dashMatrix"[\s\S]*dash-matrix/, 'the healthy matrix stays');
    assert.doesNotMatch(h.elements.dashNotice.innerHTML, /unexpected shape/, 'one malformed panel is not a global failure');
}
// A slow read is single-flight and expiry prevents any late paint or further read.
{
    const h = harness(1, true); h.renderAnalytics(); await settle();
    const original = h.elements.dashKpis.innerHTML;
    let finish;
    h.setResponse((name, args, previous) => name === 'space_activity_summary' ? new Promise(resolve => { finish = () => resolve(previous(name, args)); }) : previous(name, args));
    h.fire(h.pending()[0]); await settle();
    const count = h.calls.length;
    h.ctx.refresh.refresh(); h.resize(340, 844); await settle();
    assert.equal(h.calls.length, count, 'no overlap or scope change during a slow read');
    h.nextSession();
    finish(); await settle();
    assert.equal(h.elements.dashKpis.innerHTML, original, 'an old session cannot paint');
    assert.equal(h.pending().length, 0);
    assert.equal(h.calls.length, count, 'no dependent read after session expiry');
}
{
    const h = harness(1); let finish;
    h.setResponse(() => new Promise(resolve => { finish = resolve; }));
    h.render(); await settle(); h.nextSession();
    finish({ status: 'ok', spaces: [{ space_id: 'private-space' }] }); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 0, 'expired inventory cannot paint tiles');
    assert.equal(h.ctx.cache.spaces, undefined);
    assert.equal(h.elements.dashKpis.innerHTML, '');
}
// A route switch or disabling auto before completion cannot repaint the old scope.
for (const cancel of ['route', 'off']) {
    const h = harness(1, true); h.renderAnalytics(); await settle();
    const original = h.elements.dashKpis.innerHTML; let finish;
    h.setResponse((name, args, previous) => name === 'space_activity_summary' ? new Promise(resolve => { finish = () => resolve(previous(name, args)); }) : previous(name, args));
    h.fire(h.pending()[0]); await settle();
    if (cancel === 'route') { h.ctx.AdminRouter.epoch++; h.ctx.refresh.clearRoute(); }
    else h.ctx.refresh.configure({ enabled: false, intervalSeconds: 15 });
    finish(); await settle();
    assert.equal(h.elements.dashKpis.innerHTML, original);
    assert.equal(h.pending().length, 0);
}
// A view may render after whoami failed: never bypass the inactive controller.
{
    const h = harness(1); h.ctx.refresh.endSession(); h.render(); await settle();
    assert.equal(h.calls.length, 0);
    assert.match(h.elements.dashNotice.innerHTML, /Refresh unavailable\. Sign out and sign in again\./);
    assert.equal(h.ctx.refresh.state().available, false);
    assert.equal(h.pending().length, 0);
}
// A failed initial inventory is unavailable, not a fake empty count or perpetual loading; statistics still load.
{
    const h = harness(1); h.setResponse((name, args, previous) => name === 'space_list' ? { status: 'error', message: 'Inventory unavailable' } : previous(name, args));
    await Promise.resolve(); h.render(); await settle();
    assert.match(h.elements.dashInventoryFreshness.innerHTML, /Inventory unavailable/);
    assert.match(h.elements.dashSpacesEmpty.innerHTML, /Recent consolidations unavailable/);
    const statistics = harness(1); statistics.setResponse((name, args, previous) => name === 'space_list' ? { status: 'error', message: 'Inventory unavailable' } : previous(name, args));
    statistics.renderAnalytics(); await settle();
    assert.match(statistics.elements.dashKpis.innerHTML, /dash-kpi/, 'the statistics do not depend on the tiles');
}
// Hidden resizes read nothing; route ownership prevents a retired view resizing.
{
    const h = harness(21); h.render(); await settle();
    const before = h.calls.length; h.ctx.document.hidden = true;
    h.resize(340, 844); await settle();
    assert.equal(h.calls.length, before);
    assert.equal(h.elements.dashRecentSpaces.children.length, 6);
    h.ctx.document.hidden = false;
    h.ctx.document.dispatchEvent({ type: 'visibilitychange' }); await settle();
    assert.equal(h.elements.dashRecentSpaces.children.length, 2);
    const end = h.calls.length; h.ctx.AdminRouter.epoch++;
    h.resize(1500, 4000); await settle();
    assert.equal(h.calls.length, end);
    assert.equal(h.elements.dashRecentSpaces.children.length, 2);
}

// ═══════════════ Permissions ═══════════════
// A scoped caller: nothing instance-wide is requested or drawn, and the tiles open memory when read-only.
{
    const h = harness(1);
    h.setIdentity({ permissions: ['read'], client_name: 'Reader' });
    h.setResponse((name, args, previous) => name === 'space_activity_summary' ? clone(PAYLOADS.summary_scoped_7d) : previous(name, args));
    h.render(); await settle();
    assert.doesNotMatch(h.content.innerHTML, /dashStartConsolidationBtn/);
    assert.match(h.elements.dashRecentSpaces.children[0].innerHTML, /href="#\/spaces\/space-1\/memory\/mid">View memory →/);
    assert.ok(h.calls.every(call => !['system_health', 'live_read'].includes(call.name)));
    // #1459: the scoped statistics are drawn by Analytics.
    const reader = harness(1);
    reader.setIdentity({ permissions: ['read'], client_name: 'Reader' });
    reader.setResponse((name, args, previous) => name === 'space_activity_summary' ? clone(PAYLOADS.summary_scoped_7d) : previous(name, args));
    reader.renderAnalytics(); await settle();
    assert.doesNotMatch(reader.elements.analyticsPanels.innerHTML, /Graph volumes/, 'destinations are administrators only');
    assert.match(reader.elements.dashScope.innerHTML, /3 spaces/, 'the scope count comes from the authorized scope');
    assert.doesNotMatch(reader.content.innerHTML, /dashStartConsolidationBtn/);
    assert.ok(reader.calls.every(call => !['system_health', 'live_read'].includes(call.name)));
    const admin = harness(1); admin.renderAnalytics(); await settle();
    assert.match(admin.elements.analyticsPanels.innerHTML, /Graph volumes/);
    assert.equal(admin.elements.dashService.innerHTML, '', 'service diagnostics are not on Analytics (#1458)');
    // Operations: the scoped caller gets no service panel and no placeholder; the administrator gets the panel and the Consolidation link.
    const scoped = harness(1);
    scoped.setIdentity({ permissions: ['read'], client_name: 'Reader' });
    scoped.setResponse((name, args, previous) => name === 'space_activity_summary' ? clone(PAYLOADS.summary_scoped_7d) : previous(name, args));
    scoped.renderOps(); await settle();
    assert.equal(scoped.elements.dashService.innerHTML, '', 'no service panel and no placeholder for a scoped caller');
    assert.doesNotMatch(scoped.elements.dashActive.innerHTML, /Open Consolidation/);
    assert.ok(scoped.calls.every(call => !['system_health', 'live_read'].includes(call.name)));
    const ops = harness(1); ops.renderOps(); await settle();
    assert.match(ops.elements.dashService.innerHTML, /Service diagnostics/);
    assert.match(ops.elements.dashActive.innerHTML, /Open Consolidation/);
    assert.equal(ops.elements.dashLong.innerHTML, '', 'analytics panels stay on Analytics');
    assert.equal(ops.elements.analyticsPanels.innerHTML, '');
    assert.equal(ops.elements.dashKpis.innerHTML, '');
}
// Operations is open to a read-only session: same server allowlist, no Consolidation route anywhere.
{
    const h = harness(2);
    h.setIdentity({ permissions: ['read'], client_name: 'Reader' });
    h.renderOps(); await settle();
    assert.equal(h.elements.dashActive.hidden, false, 'a read-only session sees the active work');
    assert.doesNotMatch(h.elements.dashActive.innerHTML, /Open Consolidation|#\/consolidation/, 'no Consolidation link in the strip');
    assert.match(h.elements.dashActive.innerHTML, /not shown\.|dash-job-card/);
    assert.doesNotMatch(h.elements.dashActive.innerHTML, /open Consolidation to follow/, 'nor in the overflow note');
    h.actions['dash-job']({ space: 'billing-api', jobId: 'job-live-698' });
    assert.doesNotMatch(h.elements.adminModal.body, /Open Consolidation/);
    assert.equal(h.elements.dashService.innerHTML, '', 'even if the payload carried a service section, a non-administrator never gets the panel');
}
// Service diagnostics are administrative whatever the payload: neither painted (legacy) nor handed to the presentation (React).
for (const external of [false, true]) {
    for (const [identity, expected] of [[{ permissions: ['admin'], client_name: 'Alice' }, true], [{ permissions: ['write'], client_name: 'Writer' }, false], [{ permissions: ['read'], client_name: 'Reader' }, false], [{ permissions: ['admin'] }, false]]) {
        const h = harness(1, false, external);
        h.setIdentity(identity);
        h.setResponse((name, args, previous) => name === 'space_activity_summary' ? clone(PAYLOADS.summary_admin_7d) : previous(name, args));
        assert.ok(PAYLOADS.summary_admin_7d.service, 'the fixture carries a service section');
        h.renderOps(); await settle();
        if (external) {
            const snapshot = h.published.at(-1).snapshot;
            assert.equal(snapshot.admin, expected);
            assert.equal(snapshot.summary.state, 'ready');
            assert.equal(snapshot.summary.data.service !== undefined, expected, `published service section for ${JSON.stringify(identity.permissions)}`);
        } else {
            assert.equal(/Service diagnostics/.test(h.elements.dashService.innerHTML), expected, `legacy service paint for ${JSON.stringify(identity.permissions)}`);
        }
    }
}
// ═══════════════ Native events: selects, roving focus, readout, disclosure state ═══════════════
// #1459: the charts and their controls live on Analytics.
{
    const h = harness(1); h.renderAnalytics(); await settle();
    const listeners = h.rootListeners();
    for (const name of ['change', 'keydown', 'mouseover', 'focusin', 'mouseout', 'focusout', 'toggle']) assert.equal(typeof listeners[name], 'function', `${name} listener`);
    // Roving tab stop: arrows move, Home/End jump, the grid moves by row.
    const mk = (dataset, rest = {}) => ({ dataset, tabindex: null, focused: 0, setAttribute(k, v) { if (k === 'tabindex') this.tabindex = v; }, focus() { this.focused++; }, ...rest });
    const items = [0, 1, 2].map(i => mk({ focusKey: `bucket:${i}` }));
    const container = { dataset: { roving: 'row', rovingId: 'timeline' }, querySelectorAll: () => items };
    items.forEach(item => { item.closest = selector => selector === '[data-roving-item]' ? item : container; });
    const key = (target, name, extra = {}) => { const event = { target, key: name, prevented: false, preventDefault() { this.prevented = true; }, ...extra }; listeners.keydown(event); return event; };
    assert.equal(key(items[0], 'ArrowRight').prevented, true);
    assert.equal(items[1].focused, 1); assert.deepEqual(items.map(item => item.tabindex), ['-1', '0', '-1']);
    key(items[1], 'End'); assert.equal(items[2].focused, 1);
    key(items[2], 'ArrowRight'); assert.equal(items[2].focused, 2, 'the row stops at its end');
    key(items[2], 'Home'); assert.equal(items[0].focused, 1);
    assert.equal(key(items[0], 'a').prevented, false, 'other keys are untouched');
    const cells = [[0, 0], [0, 1], [1, 0], [1, 1]].map(([r, c]) => mk({ row: String(r), col: String(c), focusKey: `cell:${r}:${c}` }));
    const grid = { dataset: { roving: 'grid', rovingId: 'matrix' }, querySelectorAll: () => cells };
    cells.forEach(cell => { cell.closest = selector => selector === '[data-roving-item]' ? cell : grid; });
    key(cells[0], 'ArrowDown'); assert.equal(cells[2].focused, 1);
    key(cells[2], 'ArrowRight'); assert.equal(cells[3].focused, 1);
    key(cells[3], 'ArrowUp'); assert.equal(cells[1].focused, 1);
    key(cells[1], 'End', { ctrlKey: true }); assert.equal(cells[3].focused, 2);
    // Readout follows hover and focus and returns to its resting text.
    const readout = { textContent: '', dataset: { rest: 'resting' } };
    const bucket = { dataset: { readout: 'Mon: 3' }, closest: s => s === '[data-action="dash-bucket"]' ? bucket : { querySelector: () => readout } };
    listeners.mouseover({ target: bucket }); assert.equal(readout.textContent, 'Mon: 3');
    listeners.mouseout({ target: bucket }); assert.equal(readout.textContent, 'resting');
    listeners.focusin({ target: bucket }); assert.equal(readout.textContent, 'Mon: 3');
    // Selects of unknown kinds and hostile values change nothing.
    const before = h.calls.length;
    listeners.change({ target: { dataset: { filter: 'bogus' }, value: 'x' } });
    listeners.change({ target: { dataset: {}, value: 'x' } });
    h.change('space', '../../x'); await settle();
    assert.match(h.elements.dashScope.innerHTML, /All families/);
    assert.equal(h.calls.length, before, 'an invalid space id changes nothing');
}
// Disclosure state survives a repaint (the service diagnostics now live in Operations).
{
    const h = harness(1); h.renderOps(); await settle();
    const listeners = h.rootListeners();
    listeners.toggle({ target: { dataset: { details: 'service' }, open: true } });
    await h.ctx.refresh.refresh(); await settle();
    assert.match(h.elements.dashService.innerHTML, /<details class="dash-service" data-details="service" open>/);
    listeners.toggle({ target: { dataset: { details: 'service' }, open: false } });
    h.actions['dash-retry'](); await settle();
    assert.doesNotMatch(h.elements.dashService.innerHTML, /data-details="service" open/);
}
// The series toggle repaints without a read.
{
    const h = harness(1); h.renderAnalytics(); await settle();
    const before = h.calls.length;
    assert.match(h.elements.analyticsPanels.innerHTML, /data-family="compaction"[^>]*aria-pressed="true"/);
    h.actions['dash-series']({ family: 'compaction' });
    assert.equal(h.calls.length, before);
    assert.match(h.elements.analyticsPanels.innerHTML, /data-family="compaction"[^>]*aria-pressed="false"/);
    h.actions['dash-series']({ family: 'nope' });
    h.actions['dash-series']({ family: 'compaction' });
    assert.match(h.elements.analyticsPanels.innerHTML, /data-family="compaction"[^>]*aria-pressed="true"/);
}
// #1199: the same controller publishes immutable snapshots in React mode.
// No render or transport double can make an old callback act on a new view.
for (const invalidation of ['replacement', 'session', 'disconnected']) {
    const h = harness(12, false, true); h.renderAnalytics(); await settle();
    const old = h.published.at(-1);
    assert.equal(old.snapshot.summary.state, 'ready');
    assert.ok(Object.isFrozen(old.snapshot));
    assert.ok(Object.isFrozen(old.snapshot.filters));
    assert.ok(Object.isFrozen(old.snapshot.summary.data.kpis));
    assert.throws(() => { old.snapshot.filters.space = 'docs-portal'; }, TypeError);
    assert.equal(h.elements.dashKpis.innerHTML, '', 'React owns the region nodes');
    old.change('window', '24h'); await settle();
    assert.equal(h.published.at(-1).snapshot.filters.window, '24h');
    if (invalidation === 'replacement') { h.renderAnalytics(); await settle(); }
    else if (invalidation === 'session') h.nextSession();
    else h.elements.dashboardRoot.isConnected = false;
    const calls = h.calls.length, publications = h.published.length;
    old.change('space', 'docs-portal'); await settle();
    assert.equal(h.calls.length, calls, `${invalidation}: stale controls cannot issue a read`);
    assert.equal(h.published.length, publications, `${invalidation}: stale controls cannot publish`);
}
// ═══════════════ Operations (#1458): the scope lives in the link ═══════════════
const tableOf = h => h.calls.filter(call => call.name === 'space_activity_operations' && !String(call.args.outcomes || '').includes('running'));
// The query is applied to the first read of both the summary and the table, and the entry records nothing.
{
    const h = harness(3);
    h.renderOps('?space=space-1&window=24h&family=consolidation&outcome=failed&origin=manual&limit=25'); await settle();
    assert.deepEqual(h.calls[0], { name: 'space_list', args: { include_counts: false } });
    assert.deepEqual(h.calls[1].args, { window: '24h', space_ids: 'space-1', families: 'consolidation', outcomes: 'failed', rank_by: 'operations', compare: true });
    assert.deepEqual(tableOf(h)[0].args, { limit: 25, window: '24h', space_ids: 'space-1', families: 'consolidation', outcomes: 'failed', origin: 'manual' });
    assert.equal(h.elements.dashRecentSpaces.children.length, 0, 'Operations draws no recent-space tiles');
    assert.deepEqual(h.ctx.recorded || [], [], 'a link that is already canonical records nothing');
    assert.deepEqual(h.elements.opsNotices.innerHTML, '', 'and says nothing');
    assert.match(h.elements.dashFilters.innerHTML, /<option value="space-1" selected>/);
    assert.match(h.elements.dashFilters.innerHTML, /aria-label="Operations filters"/);
    // The pager is not part of the link.
    const recorded = (h.ctx.recorded || []).length;
    h.actions['dash-older'](); await settle();
    h.actions['dash-newer'](); await settle();
    assert.equal((h.ctx.recorded || []).length, recorded, 'paging records nothing');
    // The page title and region set are Operations'.
    assert.match(h.content.innerHTML, /<header>Operations/);
    assert.doesNotMatch(h.content.innerHTML, /id="dashKpis"|id="dashRecentSpaces"|dashStartConsolidationBtn/);
}
// An invalid or oversized link is reported, never applied: the defaults are read.
for (const [query, notice] of [
    ['?' + 'a'.repeat(1100), 'The link carried too much data: it was ignored.'],
    ['?space=a&' + 'z=1&'.repeat(300), 'The link carried too much data: it was ignored.'],
    ['?window=9y&space=..%2Fx&bogus=1&family=a&family=b', 'These link parameters were not valid and were ignored: family, other, space, window.'],
    ['?from=2026-10-01T00%3A00%3A00Z', 'These link parameters were not valid and were ignored: to.'],
    ['?min=500&max=100', 'These link parameters were not valid and were ignored: max, min.'],
    ['?limit=7&outcome=nope', 'These link parameters were not valid and were ignored: limit, outcome.'],
]) {
    for (const external of [false, true]) {
        const h = harness(2, false, external); h.renderOps(query); await settle();
        const label = `${query.slice(0, 40)} external=${external}`;
        if (external) assert.deepEqual([...h.published.at(-1).snapshot.notices], [notice], label);
        else assert.equal(h.elements.opsNotices.innerHTML, `<p class="dash-coverage body-small" role="status">${notice}</p>`, label);
        const summary = h.calls.find(call => call.name === 'space_activity_summary');
        assert.deepEqual(summary.args, { window: '7d', space_ids: '', families: '', outcomes: '', rank_by: 'operations', compare: true }, label);
        assert.deepEqual(tableOf(h)[0].args, { limit: 50, window: '7d' }, label + ': the defaults are read');
    }
}
// A space the session cannot see is dropped before any read, and said so.
for (const external of [false, true]) {
    const h = harness(2, false, external);
    h.renderOps('?space=ghost&family=compaction'); await settle();
    const notice = 'The space in this link is not available to this session: all authorized spaces are shown.';
    if (external) {
        const snapshot = h.published.at(-1).snapshot;
        assert.deepEqual([...snapshot.notices], [notice]);
        assert.equal(snapshot.filters.space, ''); assert.equal(snapshot.filters.family, 'compaction', 'the rest of the scope is kept');
    } else {
        assert.equal(h.elements.opsNotices.innerHTML, `<p class="dash-coverage body-small" role="status">${notice}</p>`);
        assert.doesNotMatch(h.elements.dashFilters.innerHTML, /ghost/);
    }
    assert.ok(h.calls.every(call => !JSON.stringify(call.args).includes('ghost')), 'no read ever names the unavailable space');
    assert.equal(h.calls[0].name, 'space_list', 'the inventory is read first');
    assert.deepEqual(tableOf(h)[0].args, { limit: 50, window: '7d', families: 'compaction' });
    assert.equal(h.calls.find(call => call.name === 'space_activity_summary').args.space_ids, '');
    assert.deepEqual(h.ctx.recorded, ['/operator/operations?family=compaction'], 'the corrected scope replaces the link');
    // An inventory that names the space keeps it.
    const known = harness(2, false, external); known.renderOps('?space=space-2'); await settle();
    assert.equal(known.calls.find(call => call.name === 'space_activity_summary').args.space_ids, 'space-2');
    assert.deepEqual(known.ctx.recorded || [], []);
    if (external) assert.deepEqual([...known.published.at(-1).snapshot.notices], []);
}
// A scope dropped for an unavailable space leaves a clean state: a later change does not resurrect it nor repeat the notice.
{
    const h = harness(2); h.renderOps('?space=ghost'); await settle();
    h.change('window', '24h'); await settle();
    assert.equal(h.ctx.recorded.at(-1), '/operator/operations?window=24h');
    assert.ok(h.calls.every(call => !JSON.stringify(call.args).includes('ghost')));
    assert.equal((h.elements.opsNotices.innerHTML.match(/<p /g) || []).length, 1);
}
// The Dashboard's own hand-off never fires from Operations, and Operations never starts one.
{
    const h = harness(1); h.renderOps(); await settle();
    for (const [action, data] of [['dash-bucket', { index: '3' }], ['dash-cell', { space: 'billing-api', index: '2' }], ['dash-bin', { family: 'consolidation', bin: '3' }], ['dash-inspect', { family: 'compaction' }]]) {
        h.actions[action](data); await settle();
    }
    assert.equal(h.ctx.goes, undefined, 'drill-down actions only navigate from the Dashboard');
    assert.deepEqual(h.ctx.recorded || [], []);
}
// Snapshots published to the presentation carry the mode, notices and entitlement.
{
    const dashboard = harness(1, false, true); dashboard.render(); await settle();
    assert.equal(dashboard.published.at(-1).snapshot.mode, 'dashboard');
    assert.equal(dashboard.published.at(-1).snapshot.admin, true);
    assert.deepEqual([...dashboard.published.at(-1).snapshot.notices], []);
    const ops = harness(1, false, true); ops.renderOps('?family=compaction'); await settle();
    const snapshot = ops.published.at(-1).snapshot;
    assert.equal(snapshot.mode, 'operations'); assert.equal(snapshot.filters.family, 'compaction');
    assert.equal(snapshot.page.state, 'ok');
    ops.published.at(-1).change('window', '24h'); await settle();
    assert.equal(ops.ctx.recorded.at(-1), '/operator/operations?window=24h&family=compaction', 'React filter changes are recorded too');
}
// Local Home keeps consolidation available without requesting an unsupported feed.
{
    const h = harness(2, true, true);
    h.setIdentity({ client_name: 'Local', caller_kind: 'local_declared' });
    h.ctx.toolCapabilityHint = name => ({ available: name !== 'space_hourly_summaries' });
    h.render(); await settle();
    assert.equal(h.published.at(-1).snapshot.canConsolidate, true);
    assert.equal(h.published.at(-1).snapshot.feed.message, 'Not available in local mode.');
    // #3099: a permanent refusal, never the state of a temporary failure.
    assert.equal(h.published.at(-1).snapshot.feed.state, 'local_unavailable');
    assert.equal(h.calls.filter(call => call.name === 'space_hourly_summaries').length, 0);
}
// #3099: Home refused up front in local mode carries the same permanent feed state.
{
    const h = harness(2, true, true);
    h.ctx.toolCapabilityHint = () => ({ available: false });
    h.setIdentity({ permissions: ['admin'], client_name: 'Local', caller_kind: 'local_declared' });
    h.render(); await settle();
    assert.equal(h.published.at(-1).snapshot.refused, true);
    assert.equal(h.published.at(-1).snapshot.feed.state, 'local_unavailable');
    assert.equal(h.calls.filter(call => call.name === 'space_hourly_summaries').length, 0);
}
// Local mode: the analytics are refused by the server (profile L); Operations says so and asks nothing.
{
    const local = { permissions: ['admin'], client_name: 'Local', caller_kind: 'local_declared' };
    for (const external of [false, true]) {
        const h = harness(2, true, external);
        h.ctx.toolCapabilityHint = (name, who) => { (h.hints ||= []).push([name, who.caller_kind]); return { available: false }; };
        h.setIdentity(local);
        h.renderOps('?family=compaction'); await settle();
        assert.equal(h.calls.length, 0, `no tool call in local mode (external=${external})`);
        assert.deepEqual((h.hints || []).filter(([name]) => name === 'space_activity_operations'), [['space_activity_operations', 'local_declared']]);
        if (external) assert.ok((h.hints || []).some(([name, kind]) => name === 'mid_consolidate' && kind === 'local_declared'));
        assert.equal(h.pending().length, 0, 'no refresh is scheduled');
        if (external) {
            const snapshot = h.published.at(-1).snapshot;
            assert.equal(snapshot.summary.state, 'unavailable'); assert.equal(snapshot.summary.message, 'Not available in local mode.');
            assert.equal(snapshot.page.state, 'unavailable'); assert.equal(snapshot.page.message, 'Not available in local mode.');
        } else {
            assert.match(h.elements.dashNotice.innerHTML, /Not available in local mode\./);
            assert.match(h.elements.dashOperations.innerHTML, /Not available in local mode\./);
            h.actions['dash-retry'](); await settle();
            assert.equal(h.calls.length, 0, 'even Retry reads nothing in local mode');
            assert.equal(h.elements.dashActive.innerHTML, '');
        }
        // The refusal outlives every control: Period, Space, Family, Result, Origin, Rows, Reset and Retry read nothing,
        // record nothing and leave neither a loading state nor a different scope behind (round 1, F1).
        for (const [name, value] of [['window', '24h'], ['space', 'space-1'], ['family', 'compaction'], ['outcome', 'failed'], ['origin', 'manual'], ['limit', '25']]) {
            if (external) h.published.at(-1).change(name, value); else h.change(name, value);
        }
        h.actions['dash-window']({ window: '30d' }); h.actions['dash-reset'](); h.actions['dash-retry'](); h.actions['dash-older'](); h.actions['dash-clear-table']({ field: 'range' });
        await settle();
        assert.equal(h.calls.length, 0, `no read after any control in local mode (external=${external})`);
        assert.equal((h.ctx.recorded || []).length, 0, 'and no history entry is recorded');
        if (external) {
            const snapshot = h.published.at(-1).snapshot;
            assert.equal(snapshot.refused, true);
            assert.equal(snapshot.summary.state, 'unavailable'); assert.equal(snapshot.page.state, 'unavailable');
            assert.equal(snapshot.filters.window, '7d', 'the scope did not move'); assert.equal(snapshot.filters.family, 'compaction');
        } else {
            assert.doesNotMatch(h.elements.dashNotice.innerHTML + h.elements.dashOperations.innerHTML, /Loading/);
            assert.match(h.elements.dashOperations.innerHTML, /Not available in local mode\./);
            assert.match(h.elements.dashFilters.innerHTML, /disabled/, 'the legacy controls are disabled');
        }
        await h.ctx.refresh.refresh().catch(() => {}); await settle();
        assert.equal(h.calls.length, 0, 'and an explicit refresh has nothing to read either');
    }
    // The refusal needs both conditions: a declared-local caller and a capability that is really unavailable.
    const available = harness(2); available.setIdentity(local);
    available.renderOps(); await settle();
    assert.ok(available.calls.some(call => call.name === 'space_activity_operations'), 'a capability that is available is read');
    const remote = harness(2); remote.ctx.toolCapabilityHint = () => ({ available: false });
    remote.renderOps(); await settle();
    assert.ok(remote.calls.some(call => call.name === 'space_activity_operations'), 'only a declared-local caller is refused up front');
    // #1459: Analytics carries the same up-front refusal, after every control too.
    for (const external of [false, true]) {
        const analytics = harness(2, true, external); analytics.ctx.toolCapabilityHint = () => ({ available: false }); analytics.setIdentity(local);
        analytics.renderAnalytics('?family=compaction'); await settle();
        if (external) analytics.published.at(-1).change('window', '24h'); else analytics.change('window', '24h');
        analytics.actions['dash-retry'](); analytics.actions['dash-reset'](); await settle();
        assert.equal(analytics.calls.length, 0, `no Analytics read in local mode (external=${external})`);
        assert.equal(analytics.pending().length, 0, 'no refresh is scheduled');
        assert.equal((analytics.ctx.recorded || []).length, 0);
        if (external) assert.equal(analytics.published.at(-1).snapshot.summary.message, 'Not available in local mode.');
        else assert.match(analytics.elements.dashNotice.innerHTML, /Not available in local mode\./);
    }
    // #1459: Analytics also refuses before any read while the identity is unknown.
    const unknown = harness(2, true); unknown.setIdentity({ permissions: ['admin'] });
    unknown.renderAnalytics(); await settle();
    unknown.actions['dash-retry'](); await settle();
    assert.equal(unknown.calls.length, 0, 'no Analytics read without a settled identity');
    assert.equal(unknown.pending().length, 0);
    assert.match(unknown.elements.dashNotice.innerHTML, /Identity unavailable\./);
    // Home is not gated by this view (its own copy is the shell's concern): it still reads its inventory.
    const dashboard = harness(2); dashboard.ctx.toolCapabilityHint = () => ({ available: false }); dashboard.setIdentity(local);
    dashboard.render(); await settle();
    assert.deepEqual(dashboard.calls.map(call => call.name), ['space_list']);
    assert.doesNotMatch(dashboard.elements.dashNotice.innerHTML, /Not available in local mode/);
}
console.log('admin Home runtime: ok');
