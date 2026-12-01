import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const viewPath = process.argv[2];
assert.ok(viewPath, 'views-operator.js path is required');
const source = fs.readFileSync(viewPath, 'utf8');
// Exercise the shipped string-only escaping contract; coercing in this double
// would hide numeric rendering errors in real Maintenance reports.
const shellSource = fs.readFileSync(path.join(path.dirname(viewPath), 'legacy-host.js'), 'utf8');
const escDeclaration = shellSource.match(/^const esc = .*;$/m);
assert.ok(escDeclaration, 'the shared esc declaration must be available');
const shellEsc = vm.runInNewContext(`${escDeclaration[0]}\nesc;`);

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

async function flushTasks() {
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
}

function escapeHtml(value) {
    return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
}

function plain(value) {
    return JSON.parse(JSON.stringify(value));
}

function classList(initial = []) {
    const values = new Set(initial);
    return {
        add(value) { values.add(value); },
        remove(value) { values.delete(value); },
        contains(value) { return values.has(value); },
    };
}

function element(extra = {}) {
    const listeners = {};
    return Object.assign({
        innerHTML: '',
        textContent: '',
        value: '',
        disabled: false,
        classList: classList(),
        addEventListener(type, handler) { listeners[type] = handler; },
        emit(type) {
            assert.equal(typeof listeners[type], 'function', `missing ${type} listener`);
            listeners[type]({ target: this });
        },
    }, extra);
}

function createHarness() {
    let registeredRender = null;
    let shellSessionGeneration = 0;
    const actions = {};
    const calls = [];
    const pendingBackups = [];
    const modals = [];
    const serverMessages = [];
    const toasts = [];

    const elements = {
        content: element(),
        loginOverlay: element({ classList: classList(['hidden']) }),
        opBackupsActions: element(),
        opBackupsList: element(),
        opBackupCreateSpace: element(),
        opBackupCreateDesc: element(),
        opBackupCreateErr: element(),
    };

    const document = {
        getElementById(id) { return elements[id] || null; },
    };

    const context = {
        console,
        document,
        AdminRouter: {
            epoch: 7,
            refresh() {},
        },
        AdminViews: {
            register(name, render) {
                assert.equal(name, 'operator');
                registeredRender = render;
            },
        },
        currentSessionGeneration() { return shellSessionGeneration; },
        sessionGenerationIsCurrent(generation) {
            return generation === shellSessionGeneration;
        },
        registerAction(name, handler) {
            assert.equal(actions[name], undefined, `duplicate action ${name}`);
            actions[name] = handler;
        },
        callTool(tool, args) {
            calls.push({ tool, args });
            if (tool === 'space_list') {
                return Promise.resolve({
                    status: 'ok',
                    spaces: [{ space_id: 'alpha' }, { space_id: 'beta' }],
                });
            }
            const item = deferred();
            if (tool.startsWith('backup_')) {
                pendingBackups.push({ ...item, tool, args });
            } else {
                assert.fail(`unexpected tool ${tool}`);
            }
            return item.promise;
        },
        showModal(title, bodyHTML, btnLabel, onConfirm) {
            if (bodyHTML.includes('id="opBackupCreateSpace"')) elements.opBackupCreateSpace = element();
            modals.push({ kind: 'neutral', title, bodyHTML, btnLabel, onConfirm });
        },
        showDestructiveModal(opts) {
            modals.push({ kind: 'destructive', ...opts });
        },
        showToast(kind, text) { toasts.push({ kind, text }); },
        esc: shellEsc,
        icon: name => `ICON:${name}`,
        pageHeader: title => `HEADER:${title}`,
        panel: body => `PANEL:${body}`,
        stateEmpty: options => `EMPTY:${escapeHtml(options.title)}`,
        stateError: options => `ERROR:${escapeHtml(options.message || options.title)}`,
        stateLoading: text => `LOADING:${escapeHtml(text)}`,
        stateUnavailable: text => `UNAVAILABLE:${escapeHtml(text)}`,
        serverMessage(message) {
            serverMessages.push(String(message));
            return `<SERVER>${escapeHtml(message)}</SERVER>`;
        },
        copyable: value => `<COPY>${escapeHtml(value)}</COPY>`,
        truncateMiddle: value => value,
        dataTable: (_headers, rows) => `<table>${rows}</table>`,
        fmtSize: value => `${String(value ?? '—')}B`,
        renderTimestamp: value => `<TIME>${escapeHtml(value)}</TIME>`,
        statusDot: (_kind, label) => `<STATUS>${escapeHtml(label)}</STATUS>`,
    };
    vm.createContext(context);
    vm.runInContext(source, context, { filename: viewPath });
    assert.equal(typeof registeredRender, 'function');

    return {
        actions,
        calls,
        context,
        elements,
        modals,
        pendingBackups,
        serverMessages,
        toasts,
        async render(sessionGeneration, params = { tab: 'backups' }, extra = {}) {
            shellSessionGeneration = sessionGeneration;
            registeredRender(elements.content, params, {
                ...extra,
                epoch: context.AdminRouter.epoch,
                sessionGeneration,
                identity: {
                    // Deliberately identical across generations: client_name is
                    // not a session-owner marker.
                    client_name: 'same-name-admin',
                    permissions: ['read', 'write', 'manage', 'admin'],
                },
            });
            await flushTasks();
        },
        action(name, data = {}) {
            assert.equal(typeof actions[name], 'function', `missing action ${name}`);
            return actions[name](data, element());
        },
        lastModal(kind = null) {
            const matching = kind ? modals.filter(modal => modal.kind === kind) : modals;
            assert.ok(matching.length, `no ${kind || ''} modal recorded`);
            return matching.at(-1);
        },
    };
}

async function backupsStayScopedAndReturnToGlobal() {
    const h = createHarness();
    await h.render(90, { tab: 'backups', spaceId: 'alpha' });
    assert.deepEqual(plain(h.calls), [{ tool: 'backup_list', args: { space_id: 'alpha' } }], 'Space backups never inventory all spaces');
    h.pendingBackups[0].resolve({ status: 'ok', total: 2, backups: [
        { backup_id: 'alpha/snapshot-A', space_id: 'alpha', files_count: 3 },
        { backup_id: 'beta/snapshot-B', space_id: 'beta' },
    ] });
    await flushTasks();
    assert.match(h.elements.opBackupsList.innerHTML, /alpha\/snapshot-A/);
    assert.doesNotMatch(h.elements.opBackupsList.innerHTML, /beta\/snapshot-B/);
    assert.doesNotMatch(h.elements.opBackupsActions.innerHTML, /op-backup-all/);
    h.action('op-backup-all'); assert.equal(h.modals.length, 0, 'scoped views cannot open fleet backup');
    h.action('op-backup-restore', { backupId: 'beta/snapshot-B', space: 'beta' });
    h.action('op-backup-delete', { backupId: 'beta/snapshot-B' });
    assert.equal(h.modals.length, 0, 'scoped views cannot act on another Space archive');
    h.action('op-backup-create');
    assert.equal(h.elements.opBackupCreateSpace.value, 'alpha');
    assert.equal(h.elements.opBackupCreateSpace.disabled, true);
    h.elements.opBackupCreateSpace.value = 'beta'; // disabled input is not the scope authority
    const create = h.lastModal().onConfirm(); await flushTasks();
    assert.deepEqual(plain(h.pendingBackups.at(-1).args), { space_id: 'alpha' });
    h.pendingBackups.at(-1).resolve({ status: 'created' }); await create; await flushTasks();
    assert.deepEqual(plain(h.pendingBackups.at(-1).args), { space_id: 'alpha' });
    h.pendingBackups.at(-1).resolve({ status: 'ok', backups: [{ backup_id: 'alpha/snapshot-A', space_id: 'alpha' }] });
    await flushTasks();
    h.action('op-backup-restore', { backupId: 'alpha/snapshot-A', space: 'alpha' });
    const modal = h.lastModal('destructive');
    assert.equal(modal.typedConfirmation, 'alpha/snapshot-A');
    assert.match(modal.bodyHtml, /restore never restores token allowlists/);
    assert.match(modal.bodyHtml, /Never delete and recreate/);
    assert.equal(h.calls.filter(call => call.tool === 'backup_restore').length, 0);
    const restore = modal.onConfirm(); await flushTasks();
    assert.deepEqual(plain(h.pendingBackups.at(-1).args), { backup_id: 'alpha/snapshot-A', confirm: true });
    h.pendingBackups.at(-1).resolve({ status: 'ok', space_id: 'alpha', files_restored: 3 });
    await restore; await flushTasks();
    assert.equal(h.lastModal().title, 'Restore complete');
    assert.match(h.lastModal().bodyHTML, /Access was not restored/);
    assert.match(h.lastModal().bodyHTML, /space_invite_token/);
    assert.deepEqual(plain(h.pendingBackups.at(-1).args), { space_id: 'alpha' });
    assert.equal(h.calls.filter(call => call.tool === 'space_list').length, 0);

    h.context.AdminRouter.epoch += 1;
    const before = h.calls.length;
    await h.render(90, { tab: 'backups' });
    assert.deepEqual(plain(h.calls.slice(before)), [{ tool: 'backup_list', args: {} }, { tool: 'space_list', args: { include_counts: false } }]);
    h.pendingBackups.at(-1).resolve({ status: 'ok', backups: [] }); await flushTasks();
    assert.match(h.elements.opBackupsActions.innerHTML, /op-backup-all/);
    h.action('op-backup-create');
    assert.equal(h.elements.opBackupCreateSpace.disabled, false);
    assert.equal(h.elements.opBackupCreateSpace.value, '');
    assert.match(h.lastModal().bodyHTML, /value="beta"/);
    h.action('op-backup-all');
    assert.equal(h.lastModal().title, 'Back up all spaces');
}

async function backupReadsAndRestoreCompletionsKeepTheirOwner() {
    const h = createHarness();
    await h.render(91, { tab: 'backups', spaceId: 'alpha' });
    const alpha = h.pendingBackups.at(-1);
    h.context.AdminRouter.epoch += 1;
    await h.render(91, { tab: 'backups', spaceId: 'beta' });
    h.pendingBackups.at(-1).resolve({ status: 'ok', backups: [{ backup_id: 'beta/fresh', space_id: 'beta' }] }); await flushTasks();
    const painted = h.elements.opBackupsList.innerHTML;
    alpha.resolve({ status: 'ok', backups: [{ backup_id: 'alpha/stale', space_id: 'alpha' }] }); await flushTasks();
    assert.equal(h.elements.opBackupsList.innerHTML, painted);
    h.action('op-backup-restore', { backupId: 'beta/fresh', space: 'beta' });
    const restore = h.lastModal('destructive').onConfirm(); await flushTasks();
    const pending = h.pendingBackups.at(-1);
    await h.render(92, { tab: 'backups', spaceId: 'beta' });
    const calls = h.calls.length, modals = h.modals.length;
    pending.resolve({ status: 'ok', space_id: 'beta', files_restored: 1 }); await restore; await flushTasks();
    assert.equal(h.calls.length, calls, 'old restore cannot refresh the new session');
    assert.equal(h.modals.length, modals, 'old restore cannot replace the new modal');
    h.elements.loginOverlay.classList.remove('hidden');
    const list = h.elements.opBackupsList.innerHTML;
    h.pendingBackups.at(-1).resolve({ status: 'ok', backups: [{ backup_id: 'beta/after-logout', space_id: 'beta' }] });
    await flushTasks(); assert.equal(h.elements.opBackupsList.innerHTML, list, 'logout drops pending backup reads');
}

async function invalidBackupScopeNeverFallsBackToInventory() {
    for (const spaceId of ['', '../alpha', 'alpha/beta', null]) {
        const h = createHarness();
        await h.render(93, { tab: 'backups', spaceId });
        assert.equal(h.calls.length, 0, 'invalid explicit scope must not broaden to all spaces');
        assert.match(h.elements.content.innerHTML, /Invalid space identifier/);
    }
}

// #1874: the global Maintenance route only chooses a space. It publishes the
// container of the React entry and sends nothing, whatever the caller's rights.
async function maintenanceEntryOnlyPublishesItsContainer() {
    const h = createHarness();
    const published = [];
    let aborted = null;
    h.context.HivemindLegacyHost = { maintenanceView: { external: () => true, publish: view => published.push(view) } };
    const mount = { signal: { addEventListener(type, listener) { assert.equal(type, 'abort'); aborted = listener; } } };
    await h.render(95, { tab: 'maintenance' }, { mount });
    assert.equal(h.calls.length, 0, 'the choose-space entry performs no tool call before a selection');
    assert.equal(h.modals.length, 0);
    assert.equal(h.elements.content.innerHTML, '<div id="maintenanceEntry"></div>');
    assert.equal(published.length, 1);
    assert.equal(published[0].owner, mount);
    assert.equal(published[0].identity.client_name, 'same-name-admin');
    for (const retired of ['op-maint-refresh', 'op-compact-dry', 'op-compact-apply', 'op-repair-dry', 'op-repair-apply', 'op-gc-dry', 'op-gc-consolidate', 'op-gc-delete']) {
        assert.equal(h.actions[retired], undefined, `${retired} survives on the retired page`);
    }
    aborted();
    assert.deepEqual(plain(published.at(-1)), { mount: null }, 'the route teardown withdraws the entry');
    delete h.context.HivemindLegacyHost;
    await h.render(96, { tab: 'maintenance' }, { mount });
    assert.match(h.elements.content.innerHTML, /UNAVAILABLE:Maintenance runs in each space/);
    assert.equal(h.calls.length, 0);
}

await invalidBackupScopeNeverFallsBackToInventory();
await maintenanceEntryOnlyPublishesItsContainer();
await backupsStayScopedAndReturnToGlobal();
await backupReadsAndRestoreCompletionsKeepTheirOwner();

console.log('admin operator runtime: ok');
