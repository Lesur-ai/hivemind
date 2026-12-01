import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createDashboardLauncher} from '../../frontend/portal/src/shell/dashboard-launcher.js';
import { verifySpaceBase, verifySpaceShort } from './space_base_runtime.mjs';
import { verifySpaceGraph, verifyGraphQuestions } from './space_graph_runtime.mjs';
import { verifySpaceRecovery } from './space_recovery_runtime.mjs';

// #1195 legacy host lifecycle: bootstrap ownership, idempotent registrations,
// scoped modal generations, route/fragment mounts and abortable transport.
const [apiPath, hostPath, refreshPath, appPath, capabilitiesPath] = process.argv.slice(2);
for (const [name, value] of Object.entries({ apiPath, hostPath, refreshPath, appPath, capabilitiesPath })) {
    assert.ok(value, `${name} is required`);
}
const read = file => fs.readFileSync(file, 'utf8');
const NAMED_CONTRACTS = ['esc', 'icon', 'pageHeader', 'panel', 'dataTable', 'pill', 'copyable', 'showModal',
    'showDestructiveModal', 'showToast', 'registerAction', 'AdminRouter', 'callTool', 'cache', 'fmtTimestamp'];

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
// Values built in the vm realm carry its own prototypes.
const plain = value => JSON.parse(JSON.stringify(value));

function abortError() {
    const error = new Error('The operation was aborted.');
    error.name = 'AbortError';
    return error;
}

function harness({ shell = null, withApp = false } = {}) {
    const elements = new Map();
    const docListeners = new Map();
    const windowListeners = new Map();
    const timers = new Map();
    let nextTimer = 0;
    const fetches = [];
    const fetchQueue = [];
    const loginCalls = [];
    let lookups = 0;

    class FakeElement {
        constructor(id = '') {
            this.id = id;
            this.style = {};
            this.dataset = {};
            this.attributes = new Map();
            this.listeners = new Map();
            this.isConnected = false;
            this.disabled = false;
            this.textContent = '';
            this.tabIndex = 0;
            this.inert = false;
            this.replaced = 0;
            this.html = '';
            this.classList = { add() {}, remove() {}, contains: () => false, toggle() {} };
        }
        get innerHTML() { return this.html; }
        set innerHTML(value) {
            this.html = String(value);
            if (this.id === 'adminModal') paintModal(this);
        }
        addEventListener(type, listener) {
            if (!this.listeners.has(type)) this.listeners.set(type, []);
            this.listeners.get(type).push(listener);
        }
        removeEventListener(type, listener) {
            const list = this.listeners.get(type) || [];
            const index = list.indexOf(listener);
            if (index >= 0) list.splice(index, 1);
        }
        listenerCount(type) { return (this.listeners.get(type) || []).length; }
        dispatch(type, event = {}) { for (const listener of [...(this.listeners.get(type) || [])]) listener(event); }
        // A click reaches the element, then bubbles to the delegated switchboard.
        click() {
            this.dispatch('click', { preventDefault() {} });
            const element = this;
            for (const listener of [...(docListeners.get('click') || [])]) {
                listener({ target: { closest: selector => (selector === '[data-action]' && element.dataset.action ? element : null) }, preventDefault() {} });
            }
        }
        focus() { document.activeElement = this; }
        getClientRects() { return this.isConnected ? [{}] : []; }
        closest() { return null; }
        setAttribute(name, value) { this.attributes.set(name, String(value)); }
        getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
        removeAttribute(name) { this.attributes.delete(name); }
        replaceChildren() { this.html = ''; this.replaced += 1; }
        remove() { this.isConnected = false; if (elements.get(this.id) === this) elements.delete(this.id); }
        querySelector(selector) {
            if (this.id !== 'adminModal') return null;
            if (selector === '.modal-card') return this.card || null;
            if (selector === '[data-action="close-modal"]') return this.closeButton || null;
            if (selector === 'input, textarea, select, button') return this.confirmButton || this.closeButton || null;
            return null;
        }
        querySelectorAll() { return []; }
    }

    function connect(element) {
        element.isConnected = true;
        elements.set(element.id, element);
        return element;
    }

    // innerHTML on the dialog creates its controls, as the real parser would.
    function paintModal(modal) {
        for (const control of [modal.card, modal.confirmButton, modal.closeButton]) if (control) control.remove();
        modal.title = (modal.html.match(/<h3 id="modalTitle">([\s\S]*?)<\/h3>/) || [])[1] || '';
        modal.card = connect(new FakeElement('modalCard'));
        modal.closeButton = connect(new FakeElement('modalCloseBtn'));
        modal.closeButton.dataset.action = 'close-modal';
        modal.confirmButton = modal.html.includes('id="modalConfirmBtn"') ? connect(new FakeElement('modalConfirmBtn')) : null;
    }

    const documentElement = new FakeElement('html');
    if (shell !== null) documentElement.setAttribute('data-hm-shell', shell);
    const document = {
        documentElement,
        hidden: false,
        cookie: '',
        activeElement: null,
        body: { appendChild: connect },
        getElementById(id) { lookups += 1; return elements.get(id) || null; },
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: () => new FakeElement(),
        addEventListener(type, listener) {
            if (!docListeners.has(type)) docListeners.set(type, []);
            docListeners.get(type).push(listener);
        },
        removeEventListener() {},
        dispatchEvent(event) { for (const listener of docListeners.get(event.type) || []) listener(event); },
    };
    const context = {
        console,
        document,
        window: {
            addEventListener(type, listener) {
                if (!windowListeners.has(type)) windowListeners.set(type, []);
                windowListeners.get(type).push(listener);
            },
            matchMedia: () => ({ matches: false, addEventListener() {} }),
        },
        location: { hash: '#/dashboard', origin: 'https://portal.test', replace(value) { this.hash = value; } },
        navigator: {},
        localStorage: { getItem: () => null, setItem() {} },
        CustomEvent: class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
        HTMLElement: FakeElement,
        AbortController, URLSearchParams,
        getComputedStyle: () => ({ visibility: 'visible' }),
        setTimeout(callback, delay) { const id = ++nextTimer; timers.set(id, { callback, delay }); return id; },
        clearTimeout(id) { timers.delete(id); },
        fetch(url, init) {
            fetches.push({ url, init });
            assert.ok(fetchQueue.length, `unexpected fetch ${url}`);
            const next = fetchQueue.shift();
            if (init && init.signal) {
                if (init.signal.aborted) return Promise.reject(abortError());
                init.signal.addEventListener('abort', () => next.reject(abortError()));
            }
            return next.promise;
        },
        showLogin(message) { loginCalls.push(message); },
    };
    vm.createContext(context);
    vm.runInContext(read(capabilitiesPath), context, { filename: capabilitiesPath });
    vm.runInContext(read(apiPath), context, { filename: apiPath });
    // One script scope, like the classic scripts of admin.html.
    const exposure = '\nglobalThis.__host = { api: HivemindLegacyHost, views: AdminViews, refresh: PortalRefresh, router: AdminRouter, begin: _beginSessionGeneration, current: currentSessionGeneration, epoch: () => _epoch, hint: toolCapabilityHint, closeModal, globals: { esc, icon, pageHeader, panel, dataTable, pill, copyable, showModal, showDestructiveModal, showToast, registerAction, AdminRouter, callTool, cache, fmtTimestamp } };';
    const sources = [read(hostPath), read(refreshPath)];
    if (withApp) sources.push(read(appPath));
    vm.runInContext(sources.join('\n') + exposure, context, { filename: hostPath });
    return {
        context, document, elements, docListeners, windowListeners, timers, fetches, loginCalls, FakeElement, connect,
        host: context.__host.api, views: context.__host.views, refresh: context.__host.refresh,
        router: context.__host.router, internals: context.__host,
        lookups: () => lookups,
        enqueueFetch() { const item = deferred(); fetchQueue.push(item); return item; },
        modal: () => elements.get('adminModal') || null,
        runTimers() { for (const [id, timer] of [...timers]) { timers.delete(id); timer.callback(); } },
        container(id) { return connect(new FakeElement(id)); },
    };
}

function response(body, { text } = {}) {
    return { status: 200, headers: { get: () => null }, text: text || (async () => JSON.stringify(body)) };
}

async function namedContractsResolveToTheSharedGlobals() {
    const h = harness();
    const contracts = h.host.contracts;
    assert.deepEqual(Object.keys(contracts), NAMED_CONTRACTS);
    assert.ok(Object.isFrozen(contracts) && Object.isFrozen(h.host));
    for (const name of NAMED_CONTRACTS) assert.equal(contracts[name], h.internals.globals[name], name);
    assert.equal(contracts.esc(`<a href="x" title='y'>&`), '&lt;a href=&quot;x&quot; title=&#x27;y&#x27;&gt;&amp;');
}

async function exactlyOneBootstrapIsSelected() {
    const h = harness();
    assert.equal(h.host.bootstrapOwner(), null);
    // The vm realm has its own TypeError constructor.
    assert.throws(() => h.host.selectBootstrap('other-shell'), error => error.name === 'TypeError');
    assert.equal(h.host.selectBootstrap('legacy-shell'), true);
    assert.equal(h.host.selectBootstrap('legacy-shell'), false, 'a repeat never wires the shell twice');
    assert.equal(h.host.selectBootstrap('react-shell'), false, 'the second shell never boots');
    assert.equal(h.host.bootstrapOwner(), 'legacy-shell');
    assert.equal(h.document.documentElement.getAttribute('data-hm-bootstrap'), 'legacy-shell');

    const pinned = harness({ shell: 'react' });
    assert.equal(pinned.host.selectBootstrap('legacy-shell'), false, 'a pinned React page refuses the old shell');
    assert.equal(pinned.host.selectBootstrap('react-shell'), true);
    assert.equal(harness({ shell: 'legacy' }).host.selectBootstrap('react-shell'), false);
}

// #1197: only the React bootstrap owns the Space frame, once; the legacy
// document never has an owner, so Space Detail keeps rendering its own frame.
async function onlyTheReactShellOwnsTheSpaceFrame() {
    const owner = () => {
        const updates = [];
        return { updates, update: state => updates.push(state), activeTabId: () => 'tab-memory' };
    };
    const legacy = harness();
    legacy.host.selectBootstrap('legacy-shell');
    assert.equal(legacy.host.spaceFrame.attach(owner()), false, 'the legacy document never hands its frame over');
    assert.equal(legacy.host.spaceFrame.external(), false);
    legacy.host.spaceFrame.publish({ state: 'ready' });
    assert.equal(legacy.host.spaceFrame.activeTabId(), '');

    const unselected = harness({ shell: 'react' });
    assert.equal(unselected.host.spaceFrame.attach(owner()), false, 'no owner before the React bootstrap is selected');

    const react = harness({ shell: 'react' });
    react.host.selectBootstrap('react-shell');
    assert.equal(react.host.spaceFrame.attach({ update() {} }), false, 'an owner without activeTabId is refused');
    const first = owner();
    assert.equal(react.host.spaceFrame.attach(first), true);
    assert.equal(react.host.spaceFrame.attach(owner()), false, 'a second owner is refused');
    assert.equal(react.host.spaceFrame.external(), true);
    react.host.spaceFrame.publish({ state: 'ready', spaceId: 'demo' });
    react.host.spaceFrame.publish(null);
    assert.equal(first.updates.length, 1);
    assert.equal(first.updates[0].spaceId, 'demo');
    assert.ok(Object.isFrozen(first.updates[0]), 'the owner receives a frozen copy');
    assert.equal(react.host.spaceFrame.activeTabId(), 'tab-memory');

    // #1520 extends this owner oracle to the public route adapter. The host
    // retains the epoch on accepted primary transitions, but disposes it when
    // the adapter declines a different space or an accessory destination.
    const adapter = harness({ shell: 'react' });
    adapter.host.selectBootstrap('react-shell');
    const mapped = [], fallback = [];
    adapter.container('content');
    assert.equal(legacy.host.spaceBase.attach({ render() {} }), false);
    assert.equal(adapter.host.spaceBase.attach({ render() {}, renderPublic(container, params, ctx) {
        mapped.push({ params, ctx }); return params.tab !== 'backups';
    }, transition(route) {
        return route.view === 'space-detail' && route.params.spaceId === 'demo' && route.params.tab === 'settings';
    } }), true);
    adapter.views.register('space-detail', (container, params) => fallback.push(params));
    adapter.context.location.hash = '#/spaces/demo'; adapter.router._dispatch();
    assert.equal(mapped.at(-1).params.tab, undefined, 'React root remains Overview without normalization');
    const frameEpoch = adapter.router.epoch;
    adapter.context.location.hash = '#/spaces/demo/settings'; adapter.router._dispatch();
    assert.equal(adapter.router.epoch, frameEpoch, 'accepted tab transition retains the frame mount');
    assert.equal(mapped.length, 1);
    adapter.context.location.hash = '#/spaces/beta/memory/long'; adapter.router._dispatch();
    assert.equal(adapter.router.epoch, frameEpoch + 1);
    assert.equal(mapped.at(-1).params.tier, 'long');
    assert.equal(mapped[0].ctx.signal.aborted, true);
    adapter.context.location.hash = '#/spaces/beta/backups'; adapter.router._dispatch();
    assert.equal(fallback.at(-1).tab, 'backups');

    // #1871: the React shell has no status page for LONG or for the Documents tab. Their old addresses are replaced
    // (never pushed, so Back does not loop) by the content that carries the status; other panels keep their routes.
    for (const [from, to] of [
        ['#/spaces/beta/long/overview', '#/spaces/beta/memory/long'], ['#/spaces/beta/long', '#/spaces/beta/memory/long'],
        ['#/spaces/beta/documents/overview', '#/spaces/beta/documents'],
    ]) {
        adapter.context.location.hash = from; adapter.router._dispatch();
        assert.equal(adapter.context.location.hash, to, `${from} opens its content`);
    }
    for (const kept of ['long/graph', 'long/ontology', 'documents/graph', 'documents/ontology']) {
        const [tab, panel] = kept.split('/');
        adapter.context.location.hash = `#/spaces/beta/${kept}`; adapter.router._dispatch();
        assert.equal(adapter.context.location.hash, `#/spaces/beta/${kept}`, `${kept} keeps its route`);
        assert.deepEqual([mapped.at(-1).params.tab, mapped.at(-1).params.panel], [tab, panel], `${kept} reaches the renderer unchanged`);
    }

    for (const [alias, source, family] of [['long/pending', null, 'pending'], ['documents/jobs', 'documents', 'indexing'], ['long/jobs', 'documents', 'indexing'], ['consolidation', null, 'consolidation']]) {
        adapter.context.location.hash = `#/spaces/beta/${alias}`; adapter.router._dispatch();
        assert.equal(adapter.context.location.hash, `#/spaces/beta/${alias}`, 'operational alias keeps its history entry without redirect loops');
        const params = mapped.at(-1).params, query = new URLSearchParams(params.query);
        assert.equal(params.tab, 'activity');
        assert.equal(query.get('source'), source); assert.equal(query.get('family'), family);
    }

    // #1206 extends the existing presentation-owner oracle to Join. No
    // controller, session, timer or transport is created by this surface.
    const renders = [], summaries = [];
    const joinOwner = { render: view => renders.push(view), sync: view => summaries.push(view) };
    assert.equal(legacy.host.meshJoin.attach(joinOwner), false);
    assert.equal(legacy.host.meshJoin.external(), false);
    legacy.host.meshJoin.render({ phase: 'form' });
    legacy.host.meshJoin.sync({ disabled: true });
    assert.equal(renders.length, 0);
    assert.equal(unselected.host.meshJoin.attach(joinOwner), false);
    assert.equal(react.host.meshJoin.attach({ render() {} }), false);
    assert.equal(react.host.meshJoin.attach(joinOwner), true);
    assert.equal(react.host.meshJoin.attach(joinOwner), false);
    assert.equal(react.host.meshJoin.external(), true);
    react.host.meshJoin.render({ phase: 'form' });
    react.host.meshJoin.sync({ disabled: false });
    assert.equal(renders[0].phase, 'form');
    assert.equal(summaries[0].disabled, false);

    // #1875: the Mesh workspace is a presentation surface with the same
    // React-only, single-owner rule; a publication reaches the owner as a
    // frozen copy and nothing is published without an owner.
    const workspaceViews = [];
    const workspaceOwner = { update: view => workspaceViews.push(view) };
    assert.equal(legacy.host.meshWorkspace.attach(workspaceOwner), false);
    assert.equal(legacy.host.meshWorkspace.external(), false);
    legacy.host.meshWorkspace.publish({ phase: 'ready' });
    assert.equal(workspaceViews.length, 0);
    assert.equal(unselected.host.meshWorkspace.attach(workspaceOwner), false);
    assert.equal(react.host.meshWorkspace.attach({ render() {} }), false);
    assert.equal(react.host.meshWorkspace.attach(workspaceOwner), true);
    assert.equal(react.host.meshWorkspace.attach({ update() {} }), false);
    assert.equal(react.host.meshWorkspace.external(), true);
    const published = { phase: 'ready', attention: [] };
    react.host.meshWorkspace.publish(published);
    react.host.meshWorkspace.publish(null);
    assert.equal(workspaceViews.length, 1);
    assert.notEqual(workspaceViews[0], published);
    assert.equal(Object.isFrozen(workspaceViews[0]), true);
    assert.equal(workspaceViews[0].phase, 'ready');

    // #1510 uses the same once-only React ownership rule for its dormant port.
    const baseCalls = [];
    const baseOwner = { render: (...args) => { baseCalls.push(args); return 'mounted'; } };
    assert.equal(legacy.host.spaceBase.attach(baseOwner), false);
    assert.equal(unselected.host.spaceBase.attach(baseOwner), false);
    assert.equal(react.host.spaceBase.attach({}), false);
    assert.equal(react.host.spaceBase.attach(baseOwner), true);
    assert.equal(react.host.spaceBase.attach(baseOwner), false);
    assert.equal(react.host.spaceBase.render('container', {spaceId:'demo'}, 'context'), 'mounted');
    assert.equal(baseCalls.length, 1);
    assert.equal(legacy.host.spaceBase.render(), null);

}

// #1201: only the React bootstrap owns the Access presentation, once; the
// legacy document never has an owner, so Access keeps rendering its page and
// dialogs itself. Page and dialog are separate frozen copies; null closes.
async function onlyTheReactShellOwnsTheLongView() {
    const legacy = harness();
    legacy.host.selectBootstrap('legacy-shell');
    assert.equal(legacy.host.longView.attach({}), false, 'the legacy document never hands LONG over');
    assert.equal(legacy.host.longView.external(), false);

    const unselected = harness({ shell: 'react' });
    assert.equal(unselected.host.longView.attach({}), false, 'no owner before the React bootstrap is selected');

    const react = harness({ shell: 'react' });
    react.host.selectBootstrap('react-shell');
    assert.equal(react.host.longView.attach(null), false, 'a non-object owner is refused');
    assert.equal(react.host.longView.external(), false);
    assert.equal(react.host.longView.attach({}), true);
    assert.equal(react.host.longView.attach({}), false, 'a second owner is refused');
    assert.equal(react.host.longView.external(), true);
    const dialogs = [];
    const port = harness({ shell: 'react' });
    port.host.selectBootstrap('react-shell');
    assert.equal(port.host.longView.attach({ dialog: view => dialogs.push(view) }), true);
    port.host.longView.dialog({ preimageId: 'synthetic-capture' });
    port.host.longView.dialog(null);
    assert.equal(dialogs[0].preimageId, 'synthetic-capture');
    assert.ok(Object.isFrozen(dialogs[0]));
    assert.equal(dialogs[1], null);
    legacy.host.longView.dialog({ preimageId: 'ignored' });
}

// #1198: only the React bootstrap owns the Consolidation view, once.
async function onlyTheReactShellOwnsTheConsolidationView() {
    const legacy = harness();
    legacy.host.selectBootstrap('legacy-shell');
    assert.equal(legacy.host.consolidationView.attach({}), false, 'the legacy document never hands its tiles over');
    assert.equal(legacy.host.consolidationView.external(), false);

    const unselected = harness({ shell: 'react' });
    assert.equal(unselected.host.consolidationView.attach({}), false, 'no owner before the React bootstrap is selected');

    const react = harness({ shell: 'react' });
    react.host.selectBootstrap('react-shell');
    assert.equal(react.host.consolidationView.external(), false);
    assert.equal(react.host.consolidationView.attach(null), false, 'an owner is an object');
    assert.equal(react.host.consolidationView.attach({}), true);
    assert.equal(react.host.consolidationView.attach({}), false, 'a second owner is refused');
    assert.equal(react.host.consolidationView.external(), true);
    // An owner without the screen ports publishes, presents and notifies nothing.
    react.host.consolidationView.publish({ snapshot: {} });
    assert.equal(react.host.consolidationView.launcher(), null);
    assert.equal(react.host.consolidationView.toast('ok', 'x'), false);
    assert.equal(legacy.host.consolidationView.launcher(), null);
    assert.equal(legacy.host.consolidationView.toast('ok', 'x'), false);

    // The screen owner receives frozen publications and supplies the ports.
    const screen = harness({ shell: 'react' });
    screen.host.selectBootstrap('react-shell');
    const updates = [], toasts = [];
    const port = { active: () => true };
    assert.equal(screen.host.consolidationView.attach({
        update: view => updates.push(view), launcher: () => port,
        toast: (kind, text) => { toasts.push([kind, text]); return kind === 'ok'; },
    }), true);
    screen.host.consolidationView.publish({ mount: 'm', snapshot: { scope: '' } });
    screen.host.consolidationView.publish(null);
    assert.equal(updates.length, 1, 'only an object is published');
    assert.ok(Object.isFrozen(updates[0]));
    assert.equal(screen.host.consolidationView.launcher(), port);
    assert.equal(screen.host.consolidationView.toast('ok', 'Copied'), true);
    assert.equal(screen.host.consolidationView.toast('warn', 'x'), false, 'a refused toast falls back');
    assert.deepEqual(toasts, [['ok', 'Copied'], ['warn', 'x']]);
}

// #1203: only the React bootstrap owns the Documents panel, once; the legacy
// document never has an owner, so Space Detail keeps its own markup. The owner
// receives immutable copies of the published state and reports its filter drafts.
async function onlyTheReactShellOwnsTheDocumentsView() {
    const owner = () => {
        const updates = [];
        return { updates, update: state => updates.push(state), filters: () => ({ query: 'draft', status: '', origin: '' }) };
    };
    const legacy = harness();
    legacy.host.selectBootstrap('legacy-shell');
    assert.equal(legacy.host.documentsView.attach(owner()), false, 'the legacy document never hands its panel over');
    assert.equal(legacy.host.documentsView.external(), false);
    legacy.host.documentsView.publish({ rows: [] });
    assert.equal(legacy.host.documentsView.filters(), null, 'no owner reports no drafts');

    const unselected = harness({ shell: 'react' });
    assert.equal(unselected.host.documentsView.attach(owner()), false, 'no owner before the React bootstrap is selected');

    const react = harness({ shell: 'react' });
    react.host.selectBootstrap('react-shell');
    assert.equal(react.host.documentsView.attach({}), false, 'an owner without update is refused');
    assert.equal(react.host.documentsView.attach({ update() {} }), false, 'an owner without filters is refused');
    assert.equal(react.host.documentsView.external(), false);
    const first = owner();
    assert.equal(react.host.documentsView.attach(first), true);
    assert.equal(react.host.documentsView.attach(owner()), false, 'a second owner is refused');
    assert.equal(react.host.documentsView.external(), true);
    const published = { rows: [{ key: 'id:a' }] };
    react.host.documentsView.publish(published);
    react.host.documentsView.publish(null);
    assert.equal(first.updates.length, 1, 'only an object is published');
    assert.notEqual(first.updates[0], published, 'the owner receives a copy');
    assert.equal(Object.isFrozen(first.updates[0]), true, 'the copy is immutable');
    assert.deepEqual(react.host.documentsView.filters(), { query: 'draft', status: '', origin: '' });
}

// #1205: only the React bootstrap owns the Graph explorer presentation, once,
// with both ports; it receives a frozen copy and withdraws by mount. The legacy
// document never has an owner, so Space Detail keeps its own Graph markup.
async function onlyTheReactShellOwnsTheGraphView() {
    const owner = () => {
        const updates = [], withdrawn = [];
        return { updates, withdrawn, update: view => updates.push(view), withdraw: mount => withdrawn.push(mount) };
    };
    const legacy = harness();
    legacy.host.selectBootstrap('legacy-shell');
    const refused = owner();
    assert.equal(legacy.host.graphView.attach(refused), false, 'the legacy document never hands its Graph explorer over');
    assert.equal(legacy.host.graphView.external(), false);
    legacy.host.graphView.publish({ state: 'ready' });
    legacy.host.graphView.withdraw({});
    assert.deepEqual([refused.updates, refused.withdrawn], [[], []]);

    const unselected = harness({ shell: 'react' });
    assert.equal(unselected.host.graphView.attach(owner()), false, 'no owner before the React bootstrap is selected');

    const react = harness({ shell: 'react' });
    react.host.selectBootstrap('react-shell');
    assert.equal(react.host.graphView.attach({ update() {} }), false, 'an owner without withdraw is refused');
    assert.equal(react.host.graphView.attach({ withdraw() {} }), false, 'an owner without update is refused');
    assert.equal(react.host.graphView.external(), false);
    const first = owner();
    assert.equal(react.host.graphView.attach(first), true);
    assert.equal(react.host.graphView.attach(owner()), false, 'a second owner is refused');
    assert.equal(react.host.graphView.external(), true);
    const mount = {}, view = { mount, state: 'ready' };
    react.host.graphView.publish(view);
    react.host.graphView.publish(null);
    assert.equal(first.updates.length, 1, 'only an object view-model is published');
    assert.notEqual(first.updates[0], view);
    assert.equal(Object.isFrozen(first.updates[0]), true);
    assert.equal(first.updates[0].mount, mount);
    react.host.graphView.withdraw(null);
    react.host.graphView.withdraw(mount);
    assert.deepEqual(first.withdrawn, [mount]);
}

async function oldShellWiresNothingWhenNotSelected() {
    const selected = harness({ withApp: true });
    assert.equal(selected.host.bootstrapOwner(), 'legacy-shell');
    assert.equal((selected.windowListeners.get('hashchange') || []).length, 1);

    const other = harness({ shell: 'react', withApp: true });
    assert.equal(other.host.bootstrapOwner(), null);
    assert.equal((other.windowListeners.get('hashchange') || []).length, 0, 'no route dispatch beside the React shell');
    const ready = other.docListeners.get('DOMContentLoaded') || [];
    assert.equal(ready.length, 1);
    const before = other.lookups();
    assert.doesNotThrow(() => ready[0]({}));
    // Checked before and after the session probe settles: a mutant that wires
    // the shell fails here rather than in its later login continuation.
    assert.equal(other.lookups(), before, 'the unselected shell touches no element');
    await flush();
    assert.equal(other.lookups(), before, 'the unselected shell touches no element');
    assert.equal(other.fetches.length, 0, 'the unselected shell probes no session');
}

async function registrationsAreIdempotentAndFirstWins() {
    const h = harness();
    const calls = [];
    const owner = data => calls.push(['owner', data.value]);
    const intruder = data => calls.push(['intruder', data.value]);
    assert.equal(h.context.registerAction('host-test', owner), true);
    assert.equal(h.context.registerAction('host-test', owner), true, 'repeating a registration is a no-op');
    assert.equal(h.context.registerAction('host-test', intruder), false, 'a different handler is refused');
    const button = { dataset: { action: 'host-test', value: 'v' } };
    const click = h.docListeners.get('click');
    assert.equal(click.length, 1, 'one delegated switchboard');
    click[0]({ target: { closest: selector => (selector === '[data-action]' ? button : null) }, preventDefault() {} });
    assert.deepEqual(calls, [['owner', 'v']]);

    const render = () => {};
    assert.equal(h.views.register('host-view', render), true);
    assert.equal(h.views.register('host-view', render), true);
    assert.equal(h.views.register('host-view', () => {}), false);
    assert.equal(h.views.get('host-view'), render);
}

async function staleConfirmNeverClosesANewerDialog() {
    const h = harness();
    const gate = deferred();
    h.context.showModal('First', '<p>first</p>', 'Confirm', async () => { await gate.promise; return true; });
    const first = h.elements.get('modalConfirmBtn');
    first.focus();
    first.click();
    assert.equal(h.document.activeElement, h.modal().card, 'pending confirm keeps focus on the modal card before disabling');
    h.context.showModal('Second', '<p>second</p>');
    gate.resolve();
    await flush();
    assert.equal(h.modal().style.display, 'flex', 'the late confirm must not close the replacement');
    assert.equal(h.modal().title, 'Second');

    // A confirm that settles after an explicit close does not close again,
    // which would move focus away from where the close returned it.
    h.container('content');
    const opener = h.connect(new h.FakeElement('opener'));
    h.internals.closeModal();
    opener.focus();
    const settled = deferred();
    h.context.showModal('Closing', '', 'Confirm', async () => { await settled.promise; return true; });
    h.elements.get('modalConfirmBtn').click();
    h.internals.closeModal();
    assert.equal(h.document.activeElement, opener);
    settled.resolve();
    await flush();
    assert.equal(h.document.activeElement, opener, 'no second close after an explicit close');

    // ... nor close the next dialog either.
    const late = deferred();
    h.context.showModal('Third', '', 'Confirm', async () => { await late.promise; return true; });
    h.elements.get('modalConfirmBtn').click();
    h.internals.closeModal();
    h.context.showModal('Fourth', '');
    late.resolve();
    await flush();
    assert.equal(h.modal().title, 'Fourth');
    assert.equal(h.modal().style.display, 'flex');
}

async function currentConfirmClosesAndRestoresFocus() {
    const h = harness();
    const opener = h.connect(new h.FakeElement('opener'));
    opener.focus();
    h.context.showModal('Question', '', 'OK', async () => true);
    assert.notEqual(h.document.activeElement, opener, 'the dialog takes focus');
    h.elements.get('modalConfirmBtn').click();
    await flush();
    assert.equal(h.modal().style.display, 'none');
    assert.equal(h.document.activeElement, opener, 'focus returns to the opener');
}

async function disposalDropsTheDialogAndItsContinuations() {
    const h = harness();
    const gate = deferred();
    h.context.showModal('Pending', '', 'Confirm', async () => { await gate.promise; return true; });
    h.elements.get('modalConfirmBtn').click();
    const before = h.host.modalGeneration();
    h.host.disposeModal();
    assert.equal(h.modal(), null, 'the single #adminModal node is removed');
    assert.ok(h.host.modalGeneration() > before);
    h.context.showModal('After', '');
    gate.resolve();
    await flush();
    assert.equal(h.modal().title, 'After');
    assert.equal(h.modal().style.display, 'flex');
}

async function hiddenOrReplacedConfirmControlsAreInert() {
    const h = harness();
    const calls = [];
    h.context.showModal('Delete', '', 'Delete', async () => { calls.push('first'); return false; });
    const first = h.elements.get('modalConfirmBtn');
    h.internals.closeModal();
    first.click();
    await flush();
    assert.deepEqual(calls, [], 'a hidden dialog cannot confirm');
    h.context.showModal('Delete', '', 'Delete', async () => { calls.push('second'); return false; });
    const second = h.elements.get('modalConfirmBtn');
    h.context.showModal('Delete', '', 'Delete', async () => { calls.push('third'); return false; });
    second.click();
    h.elements.get('modalConfirmBtn').click();
    await flush();
    assert.deepEqual(calls, ['third'], 'only the current dialog confirms');
}

async function disposedFragmentReleasesItsDialogAndRefresh() {
    const h = harness();
    const mutations = [];
    const reads = [];
    let pending = null;
    // A legacy view's confirm continuation, guarded like Operator's by the
    // route epoch captured when the dialog opened.
    h.views.register('operator', (container, params) => {
        const epoch = h.router.epoch;
        h.context.showModal('Restore backup', '', 'Restore', async () => {
            if (h.router.epoch !== epoch) return false;
            if (pending) await pending.promise;
            if (h.router.epoch !== epoch) return false;
            mutations.push(params.spaceId);
            h.context.showModal('Restore complete', '');
            reads.push('backup_list');
            return false;
        });
    });
    h.views.register('consolidation', (container, params, ctx) => {
        h.refresh.register({ refresh: async () => { reads.push(params.spaceId); return {}; } }, ctx);
    });
    h.refresh.beginSession();
    h.refresh.configure({ enabled: true, intervalSeconds: 15 });
    const mount = (view, params) => h.host.mountFragment(h.container(`${view}-island`), { view, params, ...h.host.beginRoute() });

    // Confirm before submission: the flow is closed and its control is inert.
    const operator = mount('operator', { spaceId: 'alpha', tab: 'backups' });
    const confirm = h.elements.get('modalConfirmBtn');
    assert.equal(h.modal().style.display, 'flex');
    operator.dispose();
    assert.equal(h.modal().style.display, 'none', 'the fragment flow is closed through its close control');
    confirm.click();
    await flush();
    assert.deepEqual(mutations, [], 'a disposed fragment keeps no executable destructive confirm');

    // A pending response cannot resurrect the flow over a newer dialog (R2).
    pending = deferred();
    const restoring = mount('operator', { spaceId: 'beta', tab: 'backups' });
    h.elements.get('modalConfirmBtn').click();
    await flush();
    restoring.dispose();
    h.context.showModal('Shell dialog', '<p>newer</p>');
    pending.resolve();
    await flush();
    assert.equal(h.modal().title, 'Shell dialog', 'the newer dialog survives unchanged');
    assert.equal(h.modal().style.display, 'flex');
    assert.deepEqual(mutations, [], 'no effect after disposal');
    assert.deepEqual(reads, [], 'no follow-up read after disposal');
    h.internals.closeModal();

    // A dialog flow that predates the fragment is not the fragment's to close.
    h.context.showModal('Route dialog', '');
    const unrelated = mount('consolidation', { spaceId: 'gamma', embedded: true });
    unrelated.dispose();
    assert.equal(h.modal().style.display, 'flex', 'an older flow survives an unrelated disposal');
    h.internals.closeModal();

    const consolidation = mount('consolidation', { spaceId: 'alpha', embedded: true });
    assert.equal(h.refresh.state().available, true);
    assert.equal(h.refresh.state().eligible, true);
    consolidation.dispose();
    assert.equal(h.refresh.state().available, false, 'the fragment registration is released');
    assert.equal(h.timers.size, 0, 'no refresh timer outlives the fragment');
    h.runTimers();
    assert.deepEqual(reads, [], 'no read for the removed space');
}

async function abortRejectsOnceWithoutRetryOrLogin() {
    const h = harness();
    const controller = new AbortController();
    h.enqueueFetch();
    const pending = h.context.callTool('space_delete', { space_id: 'alpha', confirm: true }, { signal: controller.signal });
    controller.abort();
    await assert.rejects(pending, error => error.name === 'AbortError');
    await flush();
    assert.equal(h.fetches.length, 1, 'an aborted mutation is never retried');
    assert.equal(h.fetches[0].init.signal, controller.signal);
    assert.deepEqual(h.loginCalls, [], 'an abort is not a session failure');

    // An abort while the body is read is not reported as an invalid response.
    const body = new AbortController();
    h.enqueueFetch().resolve(response(null, { text: async () => { throw abortError(); } }));
    await assert.rejects(h.context.callTool('space_info', { space_id: 'alpha' }, { signal: body.signal }), error => error.name === 'AbortError');

    // Without a signal the request shape is unchanged.
    h.enqueueFetch().resolve(response({ status: 'ok' }));
    assert.deepEqual({ ...await h.context.callTool('space_info', { space_id: 'alpha' }) }, { status: 'ok' });
    assert.equal(Object.hasOwn(h.fetches.at(-1).init, 'signal'), false);
}

async function permissionHintsArePresentationOnly() {
    const h = harness();
    const reader = { client_name: 'reader', permissions: ['read'] };
    const admin = { client_name: 'admin', permissions: ['admin'] };
    assert.equal(h.internals.hint('admin_gc_notes', reader).available, false);
    assert.equal(h.internals.hint('admin_gc_notes', admin).available, true);
    assert.deepEqual({ ...h.internals.hint('not_a_tool', admin) }, { known: false, available: false });
    // #1666: the local hint mirrors profile L for the six post-matrix tools (core/local_mode.py).
    const local = { client_name: 'local', caller_kind: 'local_declared', permissions: [] };
    // #2913: space_auto_consolidation joined profile L on a common space.
    for (const name of ['journal_query', 'long_pending_list', 'space_activity_summary', 'space_activity_operations', 'space_auto_consolidation']) {
        assert.equal(h.internals.hint(name, local).available, true, `${name} is profile L`);
    }
    for (const name of ['admin_configuration', 'admin_gc_notes', 'space_hourly_summaries']) {
        assert.equal(h.internals.hint(name, local).available, false, `${name} is refused in local mode`);
    }
    // The hint never gates the transport: the server stays authoritative.
    h.enqueueFetch().resolve(response({ status: 'error', message: 'Permission denied' }));
    assert.deepEqual({ ...await h.context.callTool('admin_gc_notes', {}) }, { status: 'error', message: 'Permission denied' });
    assert.equal(h.fetches.length, 1);
}

function routeView(h, record) {
    return (container, params, ctx) => {
        record.push({ container, params, ctx });
        const target = h.connect(new h.FakeElement(`target-${record.length}`));
        record.at(-1).target = target;
        ctx.mount.listen(target, 'input', () => record.at(-1).inputs = (record.at(-1).inputs || 0) + 1);
        record.at(-1).timer = ctx.mount.setTimeout(() => { record.at(-1).fired = true; }, 5);
        h.refresh.register({ refresh: async () => ({}) }, ctx);
    };
}

async function routeMountsCarryIdentityAndTearDown() {
    const h = harness();
    const record = [];
    h.views.register('host-route', routeView(h, record));
    h.refresh.beginSession();
    h.refresh.configure({ enabled: true, intervalSeconds: 15 });
    const generation = h.internals.current();
    const container = h.container('island');

    assert.equal(h.host.mountRoute(container, { view: 'host-route', params: {}, sessionGeneration: generation - 1 }), null, 'stale session');
    assert.equal(h.host.mountRoute(container, { view: 'missing', params: {}, sessionGeneration: generation }), null, 'unknown view');
    assert.equal(h.host.mountRoute(container, { view: 'host-route', params: [], sessionGeneration: generation }), null, 'params object');

    const epochBefore = h.internals.epoch();
    const first = h.host.mountRoute(container, { view: 'host-route', params: { spaceId: 'alpha' }, sessionGeneration: generation });
    assert.ok(first && first.isCurrent());
    assert.equal(h.internals.epoch(), epochBefore + 1, 'one epoch per route');
    assert.equal(record[0].ctx.mount, first);
    assert.equal(record[0].ctx.signal, first.signal);
    assert.equal(record[0].ctx.epoch, h.router.epoch);
    assert.equal(record[0].ctx.sessionGeneration, generation);
    assert.equal(h.router.current().view, 'host-route');
    assert.deepEqual(plain(h.host.activeMounts()).map(({ kind, view, spaceId }) => ({ kind, view, spaceId })), [{ kind: 'route', view: 'host-route', spaceId: 'alpha' }]);
    assert.equal(h.refresh.state().available, true);
    assert.equal(record[0].target.listenerCount('input'), 1);

    // Replacing the route disposes the previous mount without clearing its container.
    const second = h.host.mountRoute(container, { view: 'host-route', params: { spaceId: 'beta' }, sessionGeneration: generation });
    assert.equal(h.internals.epoch(), epochBefore + 2);
    assert.equal(first.disposed, true);
    assert.equal(first.signal.aborted, true);
    assert.equal(record[0].target.listenerCount('input'), 0);
    assert.equal(h.timers.has(record[0].timer), false, 'the disposed mount cancelled its timer');
    assert.equal(container.replaced, 0);
    // Single refresh loop: only the current registration keeps a timer.
    h.runTimers();
    assert.equal(record[0].fired, undefined, 'a disposed mount timer never fires');
    assert.equal(record[1].fired, true);

    const epochAtDispose = h.internals.epoch();
    second.dispose();
    second.dispose();
    assert.equal(second.signal.aborted, true);
    assert.equal(record[1].target.listenerCount('input'), 0);
    assert.equal(h.internals.epoch(), epochAtDispose + 1, 'ending the current route invalidates its continuations once');
    assert.equal(h.refresh.state().available, false, 'refresh registration dropped');
    assert.equal(h.timers.size, 0, 'no timer survives the route');
    assert.equal(container.replaced, 1, 'a host-mounted route clears its island');
    assert.deepEqual(plain(h.host.activeMounts()), []);
}

async function logoutInvalidatesAndEndsTheMounts() {
    const h = harness();
    const record = [];
    h.views.register('host-route', routeView(h, record));
    h.views.register('consolidation', () => {});
    const route = h.host.mountRoute(h.container('island'), { view: 'host-route', params: {}, sessionGeneration: h.internals.current() });
    assert.ok(route);
    h.internals.begin();
    assert.equal(route.isCurrent(), false, 'a new session generation makes the mount stale at once');
    h.host.endSession();
    assert.equal(route.signal.aborted, true);
    assert.equal(record[0].target.listenerCount('input'), 0);
    h.runTimers();
    assert.equal(record[0].fired, undefined);

    const fragment = h.host.mountFragment(h.container('jobs'), {
        view: 'consolidation', params: { spaceId: 'alpha', embedded: true }, ...h.host.beginRoute(),
    });
    assert.ok(fragment);
    h.internals.begin();
    assert.equal(fragment.isCurrent(), false);
    h.host.endSession();
    assert.equal(fragment.signal.aborted, true);
}

// #1204 gap: the jobs presentation owner has no activeTabId requirement.
function onlyTheReactShellOwnsJobsPresentation() {
    for (const name of ['jobsView', 'dashboardView']) {
        const legacy = harness({ shell: 'legacy' });
        legacy.host.selectBootstrap('legacy-shell');
        let writes = 0;
        const owner = { update(state) { writes++; assert.ok(Object.isFrozen(state)); } };
        assert.equal(legacy.host[name].attach(owner), false);
        legacy.host[name].publish({ spaceId: 'demo' });
        assert.equal(writes, 0);
        const react = harness({ shell: 'react' });
        assert.equal(react.host[name].attach(owner), false);
        react.host.selectBootstrap('react-shell');
        assert.equal(react.host[name].attach({}), false);
        assert.equal(react.host[name].attach(owner), true);
        assert.equal(react.host[name].external(), true);
        assert.equal(react.host[name].attach(owner), false);
        react.host[name].publish({ spaceId: 'demo' });
        react.host[name].publish(null);
        assert.equal(writes, 1);
    }
}

async function fragmentsRequireExplicitIdentityAndNeverDuplicate() {
    const h = harness();
    const rendered = [];
    for (const view of ['consolidation', 'operator', 'space-detail']) {
        h.views.register(view, (container, params, ctx) => rendered.push({ view, container, params, ctx }));
    }
    const identity = h.host.beginRoute();
    const mount = (container, view, params, extra = {}) => h.host.mountFragment(container, { view, params, ...identity, ...extra });
    const jobs = h.container('jobs');

    assert.equal(mount(jobs, 'space-detail', { spaceId: 'alpha' }), null, 'never an implicit full Space frame');
    assert.equal(mount(jobs, 'consolidation', { spaceId: '../alpha', embedded: true }), null, 'space identity is validated');
    assert.equal(mount(jobs, 'consolidation', { spaceId: 'alpha' }), null, 'only the embedded consolidation section');
    assert.equal(mount(jobs, 'operator', { spaceId: 'alpha', tab: 'activity' }), null, 'operator sections are allowlisted');
    assert.equal(mount(jobs, 'consolidation', { spaceId: 'alpha', embedded: true }, { epoch: identity.epoch - 1 }), null, 'stale route');
    assert.equal(mount(jobs, 'consolidation', { spaceId: 'alpha', embedded: true }, { sessionGeneration: identity.sessionGeneration - 1 }), null, 'stale session');
    assert.equal(rendered.length, 0);

    const first = mount(jobs, 'consolidation', { spaceId: 'alpha', embedded: true });
    assert.ok(first);
    assert.equal(first.kind, 'fragment');
    assert.equal(first.spaceId, 'alpha');
    assert.equal(rendered[0].ctx.mount, first);
    assert.equal(rendered[0].ctx.epoch, identity.epoch);
    assert.equal(mount(h.container('other'), 'consolidation', { spaceId: 'beta', embedded: true }), null, 'no second live copy');
    assert.equal(mount(h.container('backups'), 'operator', { spaceId: 'alpha', tab: 'backups' }), null, 'one live fragment per host route');
    first.dispose();
    assert.equal(h.router.epoch, identity.epoch + 1, 'disposing the fragment ends its epoch');
    assert.equal(mount(jobs, 'consolidation', { spaceId: 'alpha', embedded: true }), null, 'its identity cannot be reused');

    const next = h.host.beginRoute();
    const backups = h.host.mountFragment(h.container('backups-2'), { view: 'operator', params: { spaceId: 'alpha', tab: 'backups' }, ...next });
    assert.ok(backups);
    const after = h.host.beginRoute();
    assert.equal(backups.disposed, true, 'a route transition disposes the fragment');
    assert.equal(after.epoch, next.epoch + 1, 'once');

    // A live legacy route renders or embeds these sections itself.
    const detail = h.host.mountRoute(h.container('island'), { view: 'space-detail', params: { spaceId: 'alpha' }, sessionGeneration: after.sessionGeneration });
    assert.ok(detail);
    for (const [view, params] of [['consolidation', { spaceId: 'alpha', embedded: true }], ['operator', { spaceId: 'alpha', tab: 'backups' }]]) {
        assert.equal(h.host.mountFragment(h.container(`beside-${view}`), { view, params, epoch: detail.epoch, sessionGeneration: detail.sessionGeneration }), null, view);
    }
}

for (const test of [
    namedContractsResolveToTheSharedGlobals,
    exactlyOneBootstrapIsSelected,
    onlyTheReactShellOwnsTheSpaceFrame,
    onlyTheReactShellOwnsTheLongView,
    onlyTheReactShellOwnsJobsPresentation,
    onlyTheReactShellOwnsTheConsolidationView,
    onlyTheReactShellOwnsTheDocumentsView,
    onlyTheReactShellOwnsTheGraphView,
    oldShellWiresNothingWhenNotSelected,
    registrationsAreIdempotentAndFirstWins,
    staleConfirmNeverClosesANewerDialog,
    currentConfirmClosesAndRestoresFocus,
    disposalDropsTheDialogAndItsContinuations,
    hiddenOrReplacedConfirmControlsAreInert,
    disposedFragmentReleasesItsDialogAndRefresh,
    abortRejectsOnceWithoutRetryOrLogin,
    permissionHintsArePresentationOnly,
    routeMountsCarryIdentityAndTearDown,
    logoutInvalidatesAndEndsTheMounts,
    fragmentsRequireExplicitIdentityAndNeverDuplicate,
]) {
    await test();
}
// #1199 extends the existing host harness: one controller, native and DS ports.
{
    const h = harness({shell:'react'});
    h.host.selectBootstrap('react-shell');
    h.router._setCurrent({view:'dashboard',params:{}});
    let rendered, port, live = true;
    const notices = [], submitted = [];
    h.host.dashboardView.attach({update(){},launcher(){
        port = createDashboardLauncher({current:()=>live,publish:view=>{rendered=view;}});
        return port;
    },toast(kind,message){notices.push({kind,message});return true;}});
    const open = (permissions=['admin']) => h.context.openConsolidationLauncher({
        spaces:[{space_id:'alpha'},{space_id:'beta'}],lanes:[{space_id:'alpha',running_job:{job_id:'running'}}],
        ctx:{epoch:h.router.epoch,sessionGeneration:h.internals.current(),identity:{client_name:'writer',permissions}},
        onSubmitted:result=>submitted.push(result),
    });
    open();
    assert.equal(rendered.confirmDisabled,true);
    rendered.change('space','alpha');
    rendered.change('scope','all');
    assert.equal(rendered.confirmLabel,'Queue after current job');
    const request=h.enqueueFetch();
    const pending=rendered.submit();
    await rendered.submit();
    assert.equal(h.fetches.length,1,'double confirmation enqueues only once');
    assert.equal(rendered.spaceDisabled,true);
    assert.deepEqual(JSON.parse(h.fetches[0].init.body).arguments,{space_id:'alpha',agent:''});
    rendered.dismiss();
    request.resolve(response({status:'queued',space_id:'alpha',job_id:'accepted-after-close'}));
    await pending;
    assert.equal(rendered,null,'a late acceptance cannot reopen a dismissed launcher');
    assert.equal(submitted.length,0,'dismissal prevents late navigation');
    assert.equal(notices.at(-1).message,'Consolidation queued');
    open(['write']);
    rendered.change('space','alpha');
    rendered.change('scope','all');
    await rendered.submit();
    assert.equal(rendered.error, 'Choose a space and the notes you have permission to consolidate.');
    assert.equal(h.fetches.length,1,'forged all-agents scope never reaches transport');
    rendered.change('scope','mine');
    port.control('space').value='forged';
    await rendered.submit();
    assert.equal(h.fetches.length,1,'forged spaces never reach transport');
    rendered.change('space','beta');
    const unknown=h.enqueueFetch();
    const unconfirmed=rendered.submit();
    unknown.resolve(response({status:'error',message:'Unknown outcome <diagnostic>'}));
    await unconfirmed;
    assert.equal(rendered.phase,'unconfirmed');
    assert.equal(rendered.message,'Unknown outcome <diagnostic>');
    await rendered.submit();
    assert.equal(h.fetches.length,2,'unknown outcomes cannot be retried from the old form');
    open();
    const previous=rendered;
    live=false;
    previous.change('space','alpha');
    await previous.submit();
    assert.equal(h.fetches.length,2,'a disposed presentation cannot submit');
    assert.equal(rendered,previous,'a disposed presentation cannot publish');
}
// #1198: on the Consolidation routes the same controller uses the screen's DS port.
{
    const h = harness({shell:'react'});
    h.host.selectBootstrap('react-shell');
    let rendered, dashboardAsked = 0;
    h.host.dashboardView.attach({update(){},launcher(){dashboardAsked++;return null;}});
    h.host.consolidationView.attach({update(){},launcher(){
        return createDashboardLauncher({current:()=>true,publish:view=>{rendered=view;}});
    }});
    for (const view of ['consolidation','space-detail']) {
        rendered = undefined;
        h.router._setCurrent({view,params:{}});
        let failure = null;
        try {
            h.context.openConsolidationLauncher({spaces:[{space_id:'alpha'}],lanes:[],spaceId:'alpha',
                ctx:{epoch:h.router.epoch,sessionGeneration:h.internals.current(),identity:{client_name:'writer',permissions:['write']}}});
        } catch (error) { failure = error; }
        assert.equal(failure,null,`${view}: the launcher never falls back to the native dialog`);
        assert.equal(rendered?.phase,'form',`${view}: the DS launcher is presented`);
        assert.deepEqual([...rendered.spaces],['alpha']);
    }
    assert.equal(dashboardAsked,0,'the Dashboard port is only asked on the Dashboard');
}

await verifySpaceBase();
verifySpaceGraph();
await verifyGraphQuestions();
await verifySpaceShort();
await verifySpaceRecovery();
console.log('admin legacy host runtime: ok');
