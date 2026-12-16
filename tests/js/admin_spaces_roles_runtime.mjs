import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { localProfileHintSource } from './local_profile_hint.mjs';

// Spaces creation roles, one in-flight request and the partial-recovery retry lock (LM2-11, #1876).
// The controller publishes a frozen snapshot and view methods to the React shell; this harness
// plays the shell. The token-administration scenarios left with the legacy token UI (#1740).
const spacesPath = process.argv[2];
assert.ok(spacesPath, 'spaces view path is required');

// Objects built inside the VM context have another realm's prototypes: compare by value.
const same = (actual, expected, message) => assert.equal(JSON.stringify(actual), JSON.stringify(expected), message);

const flush = async () => {
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
};

function node() {
    return {
        isConnected: true,
        innerHTML: '',
        contains() { return false; },
        querySelector(selector) { return selector === '#spacesRoot' ? this.mount : null; },
        querySelectorAll() { return []; },
        mount: null,
    };
}

function spacesHarness(identity, overrides = {}, { local = false } = {}) {
    let render;
    let latest = null;
    const actions = {};
    const calls = [];
    const toasts = [];
    const refreshes = [];
    const timers = [];
    // Each harness owns its identity: a scenario may change its permissions in place.
    const live = { identity: { ...identity, permissions: [...identity.permissions] } };
    identity = live.identity;
    const context = {
        console,
        cache: { spaces: [], tokens: [] },
        document: {
            getElementById() { return null; },
            querySelectorAll() { return []; },
            addEventListener() {},
        },
        HivemindLegacyHost: { spacesView: { external: () => true, publish(view) { latest = view; } } },
        AdminRouter: { epoch: 1, refresh() { refreshes.push(true); }, go() {} },
        AdminViews: { register(name, fn) { assert.equal(name, 'spaces'); render = fn; } },
        _ctx: () => ({ identity: live.identity }),
        // #2878: the deployment context the server put in the entry document (admin-api.js).
        deploymentIsLocal: () => local,
        currentSessionGeneration: () => 1,
        sessionGenerationIsCurrent: generation => generation === 1,
        registerAction(name, fn) { actions[name] = fn; },
        callTool: async (tool, args) => {
            calls.push({ tool, args });
            if (overrides[tool]) return await overrides[tool](args);
            if (tool === 'ontology_list') return { status: 'ok', ontologies: [] };
            if (tool === 'space_list') return { status: 'ok', spaces: [], total: 0 };
            if (tool === 'bank_consolidation_queues') return { status: 'ok', lanes: [] };
            if (tool === 'admin_list_tokens') throw new Error('manager/writer must not probe admin');
            return { status: 'error' };
        },
        runConsolidationBatch: async options => {
            calls.push({ tool: 'batch', args: { ids: options.ids, agent: options.agent } });
            return {};
        },
        // The legacy launcher a non-browser row action opens (#2915 records it; it has its own tests).
        openConsolidationLauncher(options) { calls.push({ tool: 'launcher', args: { spaceId: options.spaceId } }); },
        showToast(kind, message) { toasts.push({ kind, message }); },
        setTimeout(fn, ms) { const timer = { fn, ms }; timers.push(timer); return timer; },
        clearTimeout(timer) { timer.cancelled = true; },
        esc: value => String(value ?? ''),
        icon: () => '',
        truncateMiddle: value => String(value),
        fmtTimestamp: value => ({ text: String(value), title: String(value) }),
        serverMessage: message => `SERVER:${message}`,
    };
    vm.createContext(context);
    vm.runInContext(localProfileHintSource(), context); // #2915: the real local-profile hint
    vm.runInContext(fs.readFileSync(spacesPath, 'utf8'), context, { filename: spacesPath });
    const content = node();
    content.mount = node();
    return {
        actions, calls, toasts, refreshes, live, timers,
        get view() { return latest; },
        get snapshot() { return latest?.snapshot; },
        get create() { return latest?.snapshot.create; },
        creates: () => calls.filter(call => call.tool === 'space_create'),
        async open() { actions['spaces-open-create'](); await flush(); },
        render() { render(content, {}, { epoch: 1, identity: live.identity }); },
        async tick() {
            const timer = timers.find(timer => !timer.cancelled && !timer.fired && timer.ms === 60000);
            assert.ok(timer, 'an active lane schedules the live refresh');
            timer.fired = true;
            await timer.fn();
            await flush();
        },
    };
}

const MANAGER = { auth_type: 'token', permissions: ['read', 'write', 'manage'] };
// #2810: the creation form and request carry no owner label.
const VALUES = { spaceId: 'project-a', description: 'Exact description', rules: '# Exact rules' };
const EXPECTED = { space_id: 'project-a', description: 'Exact description', rules: '# Exact rules' };

async function proveSpaceCreateGate() {
    const writer = spacesHarness({ auth_type: 'token', permissions: ['read', 'write'] });
    writer.render();
    await flush();
    assert.equal(writer.snapshot.canCreate, false, 'a writer is offered no Create space control');
    await writer.open();
    assert.equal(writer.create, null, 'a forged action opens no dialog');
    assert.equal(writer.toasts.at(-1)?.kind, 'error');
    assert.equal(writer.calls.some(call => call.tool === 'space_create'), false);

    // #3814: in a signed-in session the tenant role offers Create space, as operator access does. On this line
    // the session read reports a manager membership (or a current operator who is a member) as `tenant_admin`.
    for (const [identity, expected, label] of [
        [{ auth_mode: 'browser', permissions: ['read'], operator_scope: 'none', tenant_admin: true }, true,
            'a tenant manager is offered Create space'],
        [{ auth_mode: 'browser', permissions: ['read'], operator_scope: 'none', tenant_admin: false }, false,
            'a plain member is offered no Create space control'],
        [{ auth_mode: 'browser', permissions: ['read'], operator_scope: 'none', tenant_admin: 'true' }, false,
            'only the boolean the session read reports counts'],
        [{ auth_type: 'token', permissions: ['read'], tenant_admin: true }, false,
            'the role means nothing outside a signed-in session'],
    ]) {
        const session = spacesHarness(identity);
        session.render();
        await flush();
        assert.equal(session.snapshot.canCreate, expected, label);
        await session.open();
        assert.equal(session.create?.phase ?? null, expected ? 'form' : null, label);
    }

    const manager = spacesHarness(MANAGER);
    manager.render();
    await flush();
    assert.equal(manager.snapshot.canCreate, true);
    await manager.open();
    assert.equal(manager.create.phase, 'form');
    assert.equal(manager.calls.some(call => call.tool.startsWith('admin_')), false);
    same(manager.calls.filter(call => call.tool === 'ontology_list').map(call => call.args), [{ space_id: '' }]);

    // Losing manage between opening and submitting fails closed, before any request.
    manager.live.identity.permissions = ['read'];
    manager.view.submitCreate(manager.create.id, VALUES);
    await flush();
    assert.equal(manager.creates().length, 0);
    assert.match(manager.create.error, /requires manage permission/);
}

// #2878: a local deployment (HIVEMIND_AUTH=off) has no permission entry; the Portal still offers
// creation, sends the plain request (no grant, no policy) and completes on `created`.
const LOCAL = { status: 'ok', caller_kind: 'local', authenticated: false, scope: 'local-common', auth_mode: 'off',
    mode_epoch: 1, declared_agent: 'local', client_name: 'local' };

async function proveLocalDeploymentCreatesWithoutManage() {
    const local = spacesHarness({ ...LOCAL, permissions: [] }, { space_create: async () => ({ status: 'created', space_id: 'project-a' }) },
        { local: true });
    delete local.live.identity.permissions;
    local.render();
    await flush();
    assert.equal(local.snapshot.canCreate, true, 'a local deployment always offers Create space');
    await local.open();
    assert.equal(local.create.phase, 'form');
    assert.equal(local.create.browser, false, 'the local dialog takes the non-browser path: no memory, agent or access step');
    assert.equal(local.create.local, true);
    assert.equal(local.create.canImport, false);
    local.view.submitCreate(local.create.id, VALUES);
    await flush();
    same(local.creates().map(call => call.args), [EXPECTED]);
    assert.equal(local.calls.some(call => call.tool.startsWith('admin_') || call.tool === 'space_auto_consolidation'), false);
    assert.equal(local.create, null, 'a created answer completes the dialog');
    assert.deepEqual(local.toasts.at(-1), { kind: 'ok', message: 'Space created' });
    assert.equal(local.refreshes.length, 1);

    // The same descriptor outside a local deployment is not a right: no control, refused at open and submit.
    const remote = spacesHarness({ ...LOCAL, permissions: [] });
    remote.render();
    await flush();
    assert.equal(remote.snapshot.canCreate, false);
    await remote.open();
    assert.equal(remote.create, null);
    assert.equal(remote.creates().length, 0);
}

// #2942: right after a creation the first page of the refreshed list can be refused with cursor_invalid
// (the inventory changed while it was read). A bounded retry of that first page lists the new space;
// a refusal that persists still ends in the error, and any other refusal is never retried.
async function proveFirstPageRecoversCursorInvalidAfterCreate() {
    const created = { space_id: 'project-a', display_name: 'project-a' };
    // Fires the pending one-shot timers (not the 60 s live refresh) until none is left, at most 10 rounds.
    const settle = async h => {
        for (let round = 0; round < 10; round += 1) {
            await flush();
            const due = h.timers.filter(timer => !timer.cancelled && !timer.fired && timer.ms !== 60000);
            if (!due.length) return;
            for (const timer of due) { timer.fired = true; await timer.fn(); }
        }
        assert.fail('the first-page retry must stop by itself');
    };
    const scenario = async (answers, { settled = true } = {}) => {
        let createdYet = false;
        const after = [];
        const h = spacesHarness({ ...LOCAL, permissions: [] }, {
            space_create: async () => { createdYet = true; return { status: 'created', space_id: 'project-a' }; },
            space_list: async args => {
                if (!createdYet) return { status: 'ok', spaces: [], total: 0 };
                after.push(args);
                return answers(after.length);
            },
        }, { local: true });
        delete h.live.identity.permissions;
        h.render();
        await settle(h);
        await h.open();
        h.view.submitCreate(h.create.id, VALUES);
        await flush();
        assert.equal(h.create, null, 'the creation completed');
        assert.equal(h.refreshes.length, 1, 'completion asked the router to refresh the page');
        h.render(); // what AdminRouter.refresh() does: the page renders again and reads its first page
        if (settled) await settle(h); else await flush();
        assert.ok(after.every(args => !args.cursor), 'only first pages are read again');
        return { h, after };
    };
    const refused = { status: 'error', code: 'cursor_invalid', message: 'The cursor is invalid or no longer applies' };
    const listed = { status: 'ok', spaces: [created], total: 1 };

    const once = await scenario(n => n === 1 ? refused : listed);
    assert.equal(once.after.length, 2, 'one refused first page is read once more');
    assert.equal(once.h.snapshot.status, 'ok', 'the refreshed list recovers');
    same(once.h.snapshot.rows.map(row => row.id), ['project-a'], 'the created space is listed');

    const persistent = await scenario(() => refused);
    assert.equal(persistent.after.length, 3, 'a refused first page is read again twice, then the list stops');
    assert.equal(persistent.h.snapshot.status, 'error', 'a refusal that persists is shown, not hidden');
    assert.equal(persistent.h.snapshot.resetting, false, 'the list stops loading');

    // A newer list (here a sort) started during the pause drops the pending retry.
    const superseded = await scenario(n => n === 1 ? refused : listed, { settled: false });
    same(superseded.after.map(args => args.sort), ['name'], 'the refused first page is not read again yet');
    superseded.h.view.setSort('created_at');
    await settle(superseded.h);
    same(superseded.after.map(args => args.sort), ['name', 'created_at'], 'only the newer list is read');
    same(superseded.h.snapshot.rows.map(row => row.id), ['project-a']);

    const unavailable = await scenario(() => ({ status: 'error', code: 'listing_unavailable', message: 'Listing unavailable' }));
    assert.equal(unavailable.after.length, 1, 'another refusal is never retried');
    assert.equal(unavailable.h.snapshot.status, 'error');
}

async function proveSpacePartialKeepsExactValuesAndNeverSucceeds() {
    const recoveryAction = 'Inspect <project-a/> exactly & do not delete.';
    const manager = spacesHarness(MANAGER, { space_create: async () => ({
        status: 'partial', space_id: 'project-a', recovery_required: true, message: 'commit marker not confirmed',
        recovery: { retry_safe: false, action: recoveryAction },
    }) });
    manager.render();
    await flush();
    await manager.open();
    const id = manager.create.id;
    manager.view.submitCreate(id, VALUES);
    await flush();

    assert.equal(manager.creates().length, 1);
    same(manager.creates()[0].args, EXPECTED);
    assert.equal(manager.create.phase, 'recovery', 'partial must keep the dialog open on the recovery state');
    assert.equal(manager.create.recovery.retrySafe, false);
    assert.equal(manager.create.recovery.retrySafeText, 'false');
    assert.equal(manager.create.recovery.action, recoveryAction);
    assert.equal(manager.create.recovery.message, 'commit marker not confirmed');
    assert.equal(manager.create.attempt.spaceId, 'project-a');
    assert.equal(manager.toasts.some(toast => toast.kind === 'ok'), false);
    assert.equal(manager.refreshes.length, 0);

    manager.view.retryCreate(id);
    manager.view.submitCreate(id, VALUES);
    await flush();
    assert.equal(manager.creates().length, 1, 'unsafe partial must never retry, automatically or by hand');
    manager.view.closeCreate(id);
    assert.equal(manager.create, null);
    assert.equal(manager.calls.some(call => /delete|recover/.test(call.tool)), false, 'no cleanup or recovery call');
}

async function proveRetrySafeSpacePartialAllowsOnlyManualIdenticalRetry() {
    let answer = 0;
    const manager = spacesHarness(MANAGER, { space_create: async () => ++answer === 1
        ? { status: 'partial', recovery_required: true, message: 'commit marker not confirmed',
            recovery: { retry_safe: true, action: 'retry the identical request' } }
        : { status: 'created', space_id: 'project-a' } });
    manager.render();
    await flush();
    await manager.open();
    const id = manager.create.id;
    manager.view.submitCreate(id, VALUES);
    await flush();
    assert.equal(manager.creates().length, 1);
    assert.equal(manager.create.recovery.retrySafe, true);
    await flush();
    assert.equal(manager.creates().length, 1, 'safe partial must not auto-retry');

    // The form is gone: a submit cannot send changed values, only the stored request repeats.
    manager.view.submitCreate(id, { ...VALUES, spaceId: 'other-space' });
    await flush();
    assert.equal(manager.creates().length, 1);
    manager.view.retryCreate(id);
    await flush();
    assert.equal(manager.creates().length, 2, 'operator may explicitly retry');
    same(manager.creates()[1].args, manager.creates()[0].args);
    assert.equal(manager.create, null, 'a created answer closes the dialog');
    assert.equal(manager.toasts.at(-1)?.kind, 'ok');
    assert.equal(manager.refreshes.length, 1);
}

async function proveOneRequestAndNoOldTarget() {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const manager = spacesHarness(MANAGER, { space_create: async () => { await gate; return { status: 'created' }; } });
    manager.render();
    await flush();
    await manager.open();
    const first = manager.create.id;
    manager.view.submitCreate(first, VALUES);
    manager.view.submitCreate(first, VALUES);
    await flush();
    assert.equal(manager.creates().length, 1, 'a second submission while pending sends nothing');
    assert.equal(manager.create.phase, 'pending');
    manager.view.closeCreate(first);
    assert.equal(manager.create.phase, 'pending', 'a request in flight cannot be closed over');
    release();
    await flush();
    assert.equal(manager.create, null);

    // A closed dialog's id never submits into the next opening.
    const closed = spacesHarness(MANAGER);
    closed.render();
    await flush();
    await closed.open();
    const old = closed.create.id;
    closed.view.closeCreate(old);
    assert.equal(closed.create, null);
    await closed.open();
    assert.notEqual(closed.create.id, old);
    closed.view.submitCreate(old, VALUES);
    closed.view.retryCreate(old);
    await flush();
    assert.equal(closed.creates().length, 0);
    assert.equal(closed.create.phase, 'form');

    // The same session identity is required to submit.
    closed.live.identity = { ...MANAGER };
    closed.view.submitCreate(closed.create.id, VALUES);
    await flush();
    assert.equal(closed.creates().length, 0);
    assert.match(closed.create.error, /out of date/);
}

async function proveBrowserBulkUsesOnlyManagedSpaces() {
    const rows = [
        { space_id: 'managed', session_actions: ['read', 'write', 'manage'] },
        { space_id: 'readable', session_actions: ['read'] },
        { space_id: 'writable', session_actions: ['read', 'write'] },
        { space_id: 'unknown' },
    ];
    // Global flags and operator status cannot override an individual space grant.
    const browser = spacesHarness({ auth_mode: 'browser', permissions: ['read', 'write', 'manage'],
        operator_scope: 'deployment_operator' }, {
        space_list: async () => ({ status: 'ok', spaces: rows.map(row => ({ ...row })), total: rows.length }),
    });
    browser.render();
    await flush();
    assert.equal(browser.snapshot.canConsolidate, true);
    same(browser.snapshot.rows.map(row => row.canConsolidate), [true, false, false, false]);
    for (const id of ['readable', 'writable', 'unknown']) browser.view.select(id, true);
    same(browser.snapshot.selected, [], 'forged selections cannot include non-managers');
    browser.actions['spaces-start-consolidation']({ space: 'readable' });
    assert.equal(browser.snapshot.batch, null, 'forged row actions cannot start a read-only batch');
    browser.view.selectAll(true);
    same(browser.snapshot.selected, ['managed'], 'select-all selects only manageable loaded spaces');
    browser.view.openBatch();
    assert.equal(browser.snapshot.batch.scope, 'all', 'a human has no own-agent scope');
    assert.equal(browser.snapshot.canChooseMine, false);
    browser.view.setBatchScope('mine');
    assert.equal(browser.snapshot.batch.scope, 'all', 'forged own-agent scope is refused');
    browser.view.runBatch();
    await flush();
    same(browser.calls.filter(call => call.tool === 'batch').map(call => call.args), [{ ids: ['managed'], agent: '' }]);
    browser.view.closeBatch();
    browser.actions['spaces-start-consolidation']({ space: 'managed' });
    same(browser.snapshot.batch.items.map(item => item.id), ['managed'], 'individual browser actions reuse the guarded batch');
    assert.equal(browser.snapshot.canManage, true, 'an empty selection cannot disable a manageable row confirmation');
    browser.view.closeBatch();

    // A list refresh must remove a revoked manage grant even when read survives.
    browser.view.selectAll(true);
    rows[0].session_actions = ['read'];
    browser.actions['spaces-refresh']();
    await flush();
    assert.equal(browser.snapshot.canConsolidate, false);
    same(browser.snapshot.selected, []);
    browser.view.selectAll(true);
    browser.view.openBatch();
    assert.equal(browser.snapshot.batch, null);

    const nativeRows = [{ space_id: 'managed', session_actions: ['manage', 'read', 'write'] }];
    const native = spacesHarness({ auth_mode: 'browser', permissions: ['read'] }, {
        space_list: async () => ({ status: 'ok', spaces: nativeRows.map(row => ({ ...row })), total: 1 }),
    });
    native.render();
    await flush();
    assert.equal(native.snapshot.canConsolidate, true, 'the real read-only session descriptor must not hide per-space manage');
    native.view.selectAll(true);
    native.view.openBatch();
    assert.equal(native.snapshot.canManage, true);

    // Rights may disappear while the confirmation remains open. Its frozen
    // target list must not bypass the fresh eligibility check at submission.
    const staleView = native.view;
    nativeRows[0].session_actions = ['read'];
    native.actions['spaces-refresh']();
    await flush();
    // An old view's callbacks still address the current controller, not an
    // earlier snapshot with the former manage projection.
    staleView.runBatch();
    await flush();
    assert.equal(native.calls.filter(call => call.tool === 'batch').length, 0);
    assert.match(native.snapshot.batch.error, /list changed/);
    assert.equal(staleView.snapshot.canManage, true, 'the old snapshot remains frozen');
}

// #2915: the caller of a local deployment (caller_kind local_declared, no permission entry) consolidates
// common spaces from the list, as on the Dashboard; an authenticated caller without a right still cannot.
async function proveLocalCallerConsolidatesFromTheList() {
    const listed = [{ space_id: 'alpha' }, { space_id: 'beta' }];
    const local = spacesHarness({ ...LOCAL, caller_kind: 'local_declared', permissions: [] }, {
        space_list: async () => ({ status: 'ok', spaces: listed.map(row => ({ ...row })), total: listed.length }),
    }, { local: true });
    delete local.live.identity.permissions;
    local.render();
    await flush();
    assert.equal(local.snapshot.canConsolidate, true, 'a local caller is offered consolidation');
    same(local.snapshot.rows.map(row => row.canConsolidate), [true, true]);
    local.view.selectAll(true);
    same(local.snapshot.selected, ['alpha', 'beta']);
    local.view.openBatch();
    assert.equal(local.snapshot.canChooseMine, true, 'a local caller keeps its own-agent scope');
    local.view.setBatchScope('all');
    local.view.runBatch();
    await flush();
    same(local.calls.filter(call => call.tool === 'batch').map(call => call.args), [{ ids: ['alpha', 'beta'], agent: '' }]);
    local.view.closeBatch();
    local.actions['spaces-start-consolidation']({ space: 'beta' });
    same(local.calls.filter(call => call.tool === 'launcher').map(call => call.args), [{ spaceId: 'beta' }],
        'a row action opens the consolidation launcher for that space');

    // The same list for an authenticated read-only token: nothing to consolidate, forged actions do nothing.
    const reader = spacesHarness({ auth_type: 'token', permissions: ['read'] }, {
        space_list: async () => ({ status: 'ok', spaces: listed.map(row => ({ ...row })), total: listed.length }),
    });
    reader.render();
    await flush();
    assert.equal(reader.snapshot.canConsolidate, false);
    same(reader.snapshot.rows.map(row => row.canConsolidate), [false, false]);
    reader.actions['spaces-start-consolidation']({ space: 'beta' });
    assert.equal(reader.snapshot.batch, null);
    assert.equal(reader.calls.some(call => call.tool === 'launcher'), false);
}

async function proveRowBatchPreservesUnrelatedSelection() {
    const rows = ['a', 'b', 'c'].map(space_id => ({ space_id, session_actions: ['manage', 'read', 'write'] }));
    const h = spacesHarness({ auth_mode: 'browser', permissions: ['read'] }, {
        space_list: async () => ({ status: 'ok', spaces: rows, total: 3 }),
    });
    h.render();
    await flush();
    h.view.select('a', true);
    h.view.select('b', true);
    h.actions['spaces-start-consolidation']({ space: 'c' });
    same(h.snapshot.batch.items.map(item => item.id), ['c']);
    h.actions['spaces-start-consolidation']({ space: 'a' });
    same(h.snapshot.batch.items.map(item => item.id), ['c'], 'a forged second row action cannot replace an open batch');
    same(h.snapshot.selected, ['a', 'b'], 'opening a row action must not change the selection');
    assert.equal(h.snapshot.canManage, true, 'scope follows dialog targets independently from selection');
    h.view.closeBatch();
    same(h.snapshot.selected, ['a', 'b'], 'Cancel preserves the prior selection');
    h.actions['spaces-start-consolidation']({ space: 'c' });
    h.view.runBatch();
    await flush();
    same(h.calls.filter(call => call.tool === 'batch').map(call => call.args), [{ ids: ['c'], agent: '' }]);
    same(h.snapshot.selected, ['a', 'b'], 'completion must not clear unrelated selected spaces');
    h.view.closeBatch();
    // A row already selected is consumed by its completed batch, leaving only b.
    h.actions['spaces-start-consolidation']({ space: 'a' });
    h.view.runBatch();
    await flush();
    same(h.snapshot.selected, ['b']);
}

async function proveLiveRefreshWithdrawsConfirmationRights() {
    for (const withdrawal of ['downgraded', 'removed', 'cursor_invalid', 'access_denied', 'permission_denied']) {
        let refused = false;
        let rows = ['a', 'b'].map(space_id => ({ space_id, session_actions: ['manage', 'read', 'write'] }));
        rows.push({ space_id: 'observer', session_actions: ['read'], consolidation: {
            space_id: 'observer', lane_state: 'running', queued_count: 0,
            running_job: { job_id: 'active', status: 'running' },
        } });
        const h = spacesHarness({ auth_mode: 'browser', permissions: ['read'] }, {
            space_list: async () => refused ? { status: 'error', code: withdrawal }
                : { status: 'ok', spaces: rows.map(row => ({ ...row })), total: rows.length },
        });
        h.render();
        await flush();
        h.view.selectAll(true);
        h.view.openBatch();
        const confirmation = h.view;
        same(confirmation.snapshot.batch.items.map(item => item.id), ['a', 'b']);
        rows = withdrawal === 'removed' ? rows.filter(row => row.space_id !== 'b')
            : rows.map(row => row.space_id === 'b' ? { ...row, session_actions: ['read'] } : row);
        refused = !['downgraded', 'removed'].includes(withdrawal);
        await h.tick();
        assert.equal(h.snapshot.selected.includes('b'), false, withdrawal + ': live refresh prunes withdrawn picks');
        assert.ok(h.calls.some(call => call.tool === 'space_list' && call.args.include_counts === false),
            'the oracle must use the live activity read, not manual Refresh');
        confirmation.runBatch();
        await flush();
        assert.equal(h.calls.filter(call => call.tool === 'batch').length, 0, withdrawal + ': no stale target is submitted');
        assert.match(h.snapshot.batch.error, /list changed/);
    }
}

await proveSpaceCreateGate();
await proveLocalDeploymentCreatesWithoutManage();
await proveFirstPageRecoversCursorInvalidAfterCreate();
await proveSpacePartialKeepsExactValuesAndNeverSucceeds();
await proveRetrySafeSpacePartialAllowsOnlyManualIdenticalRetry();
await proveOneRequestAndNoOldTarget();
await proveBrowserBulkUsesOnlyManagedSpaces();
await proveLocalCallerConsolidatesFromTheList();
await proveLiveRefreshWithdrawsConfirmationRights();
await proveRowBatchPreservesUnrelatedSelection();
console.log('admin spaces roles runtime: ok');
