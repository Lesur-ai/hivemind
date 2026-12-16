import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const apiPath = process.argv[2];
const appPath = process.argv[3];
assert.ok(apiPath, 'admin-api.js path is required');
assert.ok(appPath, 'admin-app.js path is required');
// #1195: the shared host (session generation, router, modal) loads before the
// shell and shares its script scope, exactly like the two classic scripts.
const hostPath = process.argv[4] || path.join(path.dirname(appPath), 'admin', 'legacy-host.js');

const apiSource = fs.readFileSync(apiPath, 'utf8');
const appSource = fs.readFileSync(hostPath, 'utf8') + '\n' + fs.readFileSync(appPath, 'utf8') + `
globalThis.__sessionHarness = {
    begin: _beginSessionGeneration,
    current: currentSessionGeneration,
    isCurrent: sessionGenerationIsCurrent,
    context: _ctx,
    showLogin,
    hideLogin,
    login: doLogin,
    logout: doLogout,
    boot: _bootAuthenticated,
    identity: () => _currentIdentity,
    matchRoute: _matchRoute,
    dispatch: () => AdminRouter._dispatch(),
    setIdentity: identity => { _currentIdentity = identity; },
    refreshHealth: refreshHeaderHealth,
    readPublicHealth: _readPublicHealth,
    wireControls: _wirePortalControls,
    buildSidebar,
    setSidebarReady: _setSidebarReady,
    readOnlyViews: READ_ONLY_VIEWS,
    router: AdminRouter,
    views: AdminViews,
    observeDeployment: observeDeploymentResponse,
};`;

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function flushTasks() {
    return new Promise(resolve => setImmediate(resolve));
}

function response(status, body = {}) {
    return {
        status,
        headers: { get: () => null },
        async json() { return body; },
        async text() { return JSON.stringify(body); },
    };
}

function classList(initial = []) {
    const values = new Set(initial);
    return {
        add(value) { values.add(value); },
        remove(value) { values.delete(value); },
        contains(value) { return values.has(value); },
        toggle(value, force) {
            if (force === true) values.add(value);
            else if (force === false) values.delete(value);
            else if (values.has(value)) values.delete(value);
            else values.add(value);
        },
    };
}

function element(extra = {}) {
    return Object.assign({
        innerHTML: '',
        textContent: '',
        value: '',
        disabled: false,
        style: {},
        isConnected: true,
        classList: classList(),
        focus() {},
        addEventListener() {},
        replaceChildren() { this.innerHTML = ''; },
        remove() { this.isConnected = false; },
        querySelector() { return null; },
        setAttribute() {},
        removeAttribute() {},
    }, extra);
}

function createHarness() {
    const fetches = [];
    const pendingFetches = [];
    const listeners = {};
    const elements = {
        loginOverlay: element({ classList: classList(['hidden']) }),
        loginError: element(),
        loginToken: element(),
        loginBtn: element({ textContent: 'Sign in' }),
        content: element(),
        identityBlock: element(),
        adminModal: element(),
        toastStack: element(),
        sidebarNav: element(),
        sidebarNavOperator: element(),
        sidebarOperatorGroup: element({ hidden: false }),
        logoutBtn: element(),
        portalCheckServices: element({ disabled: true, hidden: true }),
        portalHealth: element(),
        portalServicesBody: element(),
        headerVersion: element(),
        loginVersion: element(),
    };

    const document = {
        cookie: '',
        getElementById(id) {
            // The service-check body exists while the modal holds it, even
            // hidden: closeModal() only sets display:none, like the real DOM.
            if (id === 'portalServicesBody') {
                return elements.adminModal.innerHTML.includes('id="portalServicesBody"')
                    ? elements.portalServicesBody : null;
            }
            return elements[id] || null;
        },
        querySelectorAll() { return []; },
        querySelector() { return null; },
        addEventListener(type, handler) { listeners[type] = handler; },
        dispatchEvent(event) { listeners[event.type]?.(event); },
        createElement() { return element(); },
        body: element({ appendChild() {} }),
    };
    const window = { addEventListener() {} };
    const location = {
        hash: '#/dashboard',
        replace(value) { this.hash = value; },
    };
    // pushState moves the fragment without dispatching, like the real History API.
    const history = {
        pushed: [], replaced: [],
        replaceState(_state, _title, value) { this.replaced.push(value); location.hash = value; },
        pushState(_state, _title, value) { this.pushed.push(value); location.hash = value; },
    };

    const context = {
        console,
        document,
        window,
        location,
        history,
        navigator: {},
        PortalRefresh: {setHealthReader(reader){this.reader=reader;}, beginSession(){},endSession(){},clearRoute(){},state(){return {enabled:false};}},
        CustomEvent: class { constructor(type) { this.type = type; } },
        HTMLElement: class {},
        AbortSignal,
        setTimeout() { return 0; },
        clearTimeout() {},
        fetch(url, options) {
            fetches.push({ url, options });
            assert.ok(pendingFetches.length, `unexpected fetch: ${url}`);
            return pendingFetches.shift().promise;
        },
    };
    vm.createContext(context);
    vm.runInContext(apiSource, context, { filename: apiPath });
    vm.runInContext(appSource, context, { filename: appPath });

    return {
        api: context,
        session: context.__sessionHarness,
        elements,
        fetches,
        listeners,
        enqueueFetch() {
            const item = deferred();
            pendingFetches.push(item);
            return item;
        },
    };
}

async function rejectsUnauthorized(promise) {
    await assert.rejects(promise, /Unauthorized/);
}

async function current401InvalidatesSynchronously() {
    const h = createHarness();
    h.session.begin();
    h.session.hideLogin();
    const before = h.session.current();
    const request = h.enqueueFetch();
    const pending = h.api.callTool('space_list', {});
    request.resolve(response(401));
    await rejectsUnauthorized(pending);
    assert.equal(h.session.current(), before + 1);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), false);
    assert.equal(h.elements.loginError.textContent, 'Session expired.');
}

async function stale401CannotWipeNewerSession() {
    const h = createHarness();
    h.session.begin();
    h.session.hideLogin();
    const oldRequest = h.enqueueFetch();
    const pending = h.api.callTool('space_list', {});

    // Same displayed identity would still be a distinct cookie session.
    h.session.begin();
    const newerGeneration = h.session.current();
    h.session.hideLogin();
    h.elements.loginError.textContent = 'new session';

    oldRequest.resolve(response(401));
    await rejectsUnauthorized(pending);
    assert.equal(h.session.current(), newerGeneration);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), true);
    assert.equal(h.elements.loginError.textContent, 'new session');
}

async function staleSuccessCannotCrossSession() {
    const h = createHarness();
    h.session.begin();
    const oldRequest = h.enqueueFetch();
    const pending = h.api.callTool('space_list', {});
    h.session.begin();
    oldRequest.resolve(response(200, { status: 'ok', spaces: ['secret-a'] }));
    await assert.rejects(pending, /Stale session/);
}

async function staleNetworkFailureCannotCrossSession() {
    const h = createHarness();
    h.session.begin();
    const oldRequest = h.enqueueFetch();
    const pending = h.api.callTool('space_list', {});
    h.session.begin();
    oldRequest.reject(new Error('old network failure'));
    await assert.rejects(pending, /Stale session/);
}

async function staleBodyFailureCannotCrossSession() {
    const h = createHarness();
    h.session.begin();
    const oldRequest = h.enqueueFetch();
    const body = deferred();
    const textStarted = deferred();
    const pending = h.api.callTool('space_list', {});
    oldRequest.resolve({
        status: 200,
        headers: { get: () => null },
        text() {
            textStarted.resolve();
            return body.promise;
        },
    });
    await textStarted.promise;
    h.session.begin();
    body.reject(new Error('old body failure'));
    await assert.rejects(pending, /Stale session/);
}

async function staleWhoamiCannotRestoreIdentityOrDom() {
    const h = createHarness();
    h.session.begin();
    h.session.hideLogin();
    const whoami = h.enqueueFetch();
    const pending = h.session.boot();

    h.session.showLogin('Signed out');
    const invalidatedGeneration = h.session.current();
    const wipedHtml = h.elements.content.innerHTML;
    whoami.resolve(response(200, {
        status: 'ok',
        client_name: 'same-name',
        permissions: ['admin'],
    }));
    await pending;

    assert.equal(h.session.current(), invalidatedGeneration);
    assert.deepEqual(Object.keys(h.session.identity()), []);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), false);
    assert.equal(h.elements.content.innerHTML, wipedHtml);
    assert.doesNotMatch(h.elements.content.innerHTML, /same-name/);
}

async function logoutInvalidatesBeforeNetworkCompletes() {
    const h = createHarness();
    h.session.begin();
    h.session.hideLogin();
    h.elements.content.innerHTML = 'privileged';
    const before = h.session.current();
    const logout = h.enqueueFetch();
    const pending = h.session.logout();

    assert.equal(h.session.current(), before + 1);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), false);
    assert.doesNotMatch(h.elements.content.innerHTML, /privileged/);
    assert.match(h.elements.content.innerHTML, /state-loading/);
    assert.equal(h.elements.loginBtn.disabled, true);

    h.elements.loginToken.value = 'must-not-race-logout';
    await h.session.login();
    assert.equal(h.fetches.length, 1, 'Enter during logout must not start login');
    assert.equal(h.session.current(), before + 1);
    await h.session.logout();
    assert.equal(h.fetches.length, 1, 'overlapping logout Set-Cookie is forbidden');

    logout.resolve(response(200, { status: 'ok' }));
    await pending;
    assert.equal(h.elements.loginBtn.disabled, false);
    assert.equal(h.elements.loginBtn.textContent, 'Sign in');
}

async function supersededLoginCannotBoot() {
    const h = createHarness();
    h.elements.loginOverlay.classList.remove('hidden');
    h.elements.loginToken.value = 'token-a';
    const login = h.enqueueFetch();
    const pending = h.session.login();
    const loginGeneration = h.session.current();
    assert.equal(h.elements.loginBtn.disabled, true);

    h.session.showLogin('Superseded');
    assert.notEqual(h.session.current(), loginGeneration);
    assert.equal(h.elements.loginBtn.disabled, true);
    h.elements.loginToken.value = 'token-b';
    await h.session.login();
    assert.equal(h.fetches.length, 1, 'overlapping login Set-Cookie is forbidden');
    login.resolve(response(200, { status: 'ok' }));
    await pending;

    assert.equal(h.fetches.length, 1, 'stale login must not issue system_whoami');
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), false);
    assert.deepEqual(Object.keys(h.session.identity()), []);
    assert.equal(h.elements.loginBtn.disabled, false);
}

async function staleInitialProbeCannotUndoManualLogin() {
    const h = createHarness();
    h.elements.loginOverlay.classList.remove('hidden');
    const health = h.enqueueFetch();
    const initialProbe = h.enqueueFetch();
    h.listeners.DOMContentLoaded();

    h.elements.loginToken.value = 'manual-login';
    const login = h.enqueueFetch();
    const pendingLogin = h.session.login();
    const manualGeneration = h.session.current();
    const whoami = h.enqueueFetch();
    login.resolve(response(200, { status: 'ok' }));
    await flushTasks();
    assert.equal(h.fetches.length, 4, 'manual login must start system_whoami');
    whoami.resolve(response(200, {
        status: 'ok',
        client_name: 'manual-session',
        permissions: ['admin'],
    }));
    await pendingLogin;
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), true);
    assert.equal(h.session.identity().client_name, 'manual-session');

    initialProbe.resolve(response(401));
    health.resolve(response(200, {}));
    await flushTasks();
    assert.equal(h.session.current(), manualGeneration);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), true);
    assert.equal(h.session.identity().client_name, 'manual-session');
}

function contextExposesGeneration() {
    const h = createHarness();
    const generation = h.session.begin();
    assert.equal(h.session.context().sessionGeneration, generation);
    assert.equal(h.session.isCurrent(generation), true);
    assert.equal(h.session.isCurrent(generation - 1), false);
}

// P10-4 (#192) Mesh REST client (_meshFetch, used by meshAdminStatus/
// meshAdminMembers/meshAdminAction) — same stale-session race callTool()
// guards against, but _meshFetch RETURNS an error-shaped object instead of
// throwing, so these assert on the returned value rather than assert.rejects.
async function staleMesh401CannotWipeNewerSession() {
    const h = createHarness();
    h.session.begin();
    h.session.hideLogin();
    const oldRequest = h.enqueueFetch();
    const pending = h.api.meshAdminAction('cancel', { pair_id: 'pair_x' });

    h.session.begin();
    const newerGeneration = h.session.current();
    h.session.hideLogin();
    h.elements.loginError.textContent = 'new session';

    oldRequest.resolve(response(401));
    const result = await pending;
    assert.equal(result.status, 'error');
    assert.equal(result.message, 'Unauthorized');
    assert.equal(h.session.current(), newerGeneration);
    assert.equal(h.elements.loginOverlay.classList.contains('hidden'), true, 'a stale 401 must not re-show the login overlay over the newer session');
    assert.equal(h.elements.loginError.textContent, 'new session');
}

// #3753: the console follows the status source cursor so its readiness list stays one authoritative list.
async function meshStatusFollowsTheSourceCursor() {
    const h = createHarness();
    h.session.begin();
    const page = (rows, next) => response(200, { status: 'ok', pairings: [], source_readiness: rows.map((id) => ({ space_id: id })),
        eligible_spaces: rows, source_readiness_unavailable: false, source_readiness_unavailable_reason: '', source_readiness_next_cursor: next });
    const first = h.enqueueFetch();
    const pending = h.api.meshAdminStatus();
    first.resolve(page(['a', 'b'], '2.aaaaaaaaaaaaaaaa'));
    const second = h.enqueueFetch();
    await new Promise((resolve) => setImmediate(resolve));
    second.resolve(page(['c'], null));
    const body = await pending;
    assert.equal(JSON.stringify(body.source_readiness.map((r) => r.space_id)), '["a","b","c"]');
    assert.equal(JSON.stringify(body.eligible_spaces), '["a","b","c"]');
    assert.equal('source_readiness_next_cursor' in body, false);
    assert.match(h.fetches[1].url, /status\?source_cursor=2\.aaaaaaaaaaaaaaaa$/);
    // A failing later page leaves the list unavailable, never partial.
    const g = createHarness();
    g.session.begin();
    const firstG = g.enqueueFetch();
    const pendingG = g.api.meshAdminStatus();
    firstG.resolve(page(['a'], '1.0000000000000000'));
    const failing = g.enqueueFetch();
    await new Promise((resolve) => setImmediate(resolve));
    failing.resolve(response(500, { status: 'error' }));
    const partial = await pendingG;
    assert.equal(partial.source_readiness_unavailable, true);
    assert.equal(partial.source_readiness.length, 0);
}

// #3847: serve each console request from a handler (url -> response) until the status call settles.
async function serveMeshStatus(h, handler, budget = 80) {
    const slots = Array.from({ length: budget }, () => h.enqueueFetch());
    let settled = false;
    const pending = h.api.meshAdminStatus().finally(() => { settled = true; });
    for (let i = 0; i < budget && !settled; i += 1) {
        while (h.fetches.length <= i && !settled) await new Promise((resolve) => setImmediate(resolve));
        if (h.fetches.length > i) slots[i].resolve(handler(h.fetches[i].url, i));
    }
    return pending;
}

// #3847: more than 16 pages (2,176 spaces = 17 pages) finish with the whole list, no inventory-wide refusal.
async function meshStatusFollowsMoreThanSixteenPages() {
    const h = createHarness();
    h.session.begin();
    const total = 2176, size = 128;
    const body = (from) => {
        const ids = Array.from({ length: Math.min(size, total - from) }, (_, i) => `s${from + i}`);
        const next = from + size < total ? `${from + size}.abcdabcdabcdabcd` : null;
        return response(200, { status: 'ok', pairings: [], source_readiness: ids.map((id) => ({ space_id: id })),
            eligible_spaces: ids, source_readiness_unavailable: false, source_readiness_unavailable_reason: '',
            source_readiness_next_cursor: next });
    };
    const result = await serveMeshStatus(h, (url) => {
        const m = /source_cursor=(\d+)\./.exec(url);
        return body(m ? Number(m[1]) : 0);
    });
    assert.equal(h.fetches.length, 17);
    assert.equal(result.source_readiness.length, total);
    assert.equal(result.eligible_spaces.length, total);
    assert.equal(result.source_readiness_unavailable, false);
    assert.equal(result.source_readiness_truncated, undefined);
    assert.equal('source_readiness_next_cursor' in result, false);
}

// #3847: an inventory that changes between pages restarts the walk; no row of the old snapshot survives.
async function meshStatusRestartsWhenTheInventoryChanges() {
    const h = createHarness();
    h.session.begin();
    let calls = 0;
    const page = (ids, next) => response(200, { status: 'ok', pairings: [], source_readiness: ids.map((id) => ({ space_id: id })),
        eligible_spaces: ids, source_readiness_unavailable: false, source_readiness_unavailable_reason: '',
        source_readiness_next_cursor: next });
    const changed = () => response(409, { status: 'error', code: 'mesh_status_inventory_changed' });
    const result = await serveMeshStatus(h, (url) => {
        calls += 1;
        if (calls === 1) return page(['s0', 's1'], '2.1111111111111111');
        if (calls === 2) return changed();           // s0 deleted between pages
        if (calls === 3) return page(['s1', 's2'], '2.2222222222222222');
        return page(['s3'], null);
    });
    assert.equal(JSON.stringify(result.source_readiness.map((r) => r.space_id)), '["s1","s2","s3"]');
    assert.match(h.fetches[3].url, /source_cursor=2\.2222222222222222$/);
    // A churn that never settles is reported explicitly, never as a partial or stale list.
    const g = createHarness();
    g.session.begin();
    const unstable = await serveMeshStatus(g, (url) => (/source_cursor/.test(url) ? changed() : page(['a'], '1.3333333333333333')));
    assert.equal(unstable.source_readiness_unavailable, true);
    assert.equal(unstable.source_readiness_unavailable_reason, 'mesh_status_inventory_changed');
    assert.equal(unstable.source_readiness.length, 0);
    assert.equal(unstable.eligible_spaces.length, 0);
    // #3898: a change on the very first request restarts too; if no page ever succeeds, no status is invented.
    const f = createHarness();
    f.session.begin();
    let firstCalls = 0;
    const early = await serveMeshStatus(f, () => (++firstCalls === 1 ? changed() : page(['e0'], null)));
    assert.equal(firstCalls, 2);
    assert.equal(JSON.stringify(early.source_readiness.map((r) => r.space_id)), '["e0"]');
    assert.equal(early.source_readiness_unavailable, false);
    const never = createHarness();
    never.session.begin();
    assert.equal(await serveMeshStatus(never, () => changed()), null);
    assert.equal(never.fetches.length, 4);
    // A cursor that does not advance cannot loop forever.
    const k = createHarness();
    k.session.begin();
    const stuck = await serveMeshStatus(k, () => page(['a'], '1.4444444444444444'));
    assert.equal(stuck.source_readiness_unavailable, true);
    assert.equal(stuck.source_readiness.length, 0);
}

// #3847 R1: a simulated server whose cursor is bound to the committed markers. Unfinished prefixes
// that commit on both sides of the page boundary between two pages restart the walk: the final list
// holds every committed space exactly once, never only the later one.
async function meshStatusRestartsWhenUnfinishedPrefixesCommit() {
    const h = createHarness();
    h.session.begin();
    const names = Array.from({ length: 150 }, (_, i) => `s${String(i).padStart(3, '0')}`);
    const unfinished = new Set(['s010', 's140']);
    let requests = 0;
    const digest = (bound) => names.slice(0, bound).map((n) => (unfinished.has(n) ? 0 : 1)).join('');
    const handler = (url) => {
        requests += 1;
        const m = /source_cursor=(\d+)\.([01]*)$/.exec(url);
        const offset = m ? Number(m[1]) : 0;
        if (requests === 2) { unfinished.delete('s140'); unfinished.delete('s010'); } // both commit between pages
        if (m && m[2] !== digest(offset)) {
            return response(409, { status: 'error', code: 'mesh_status_inventory_changed' });
        }
        const end = Math.min(offset + 128, names.length);
        const ids = names.slice(offset, end).filter((n) => !unfinished.has(n));
        return response(200, { status: 'ok', pairings: [], source_readiness: ids.map((id) => ({ space_id: id })),
            eligible_spaces: ids, source_readiness_unavailable: false, source_readiness_unavailable_reason: '',
            source_readiness_next_cursor: end < names.length ? `${end}.${digest(end)}` : null });
    };
    const result = await serveMeshStatus(h, handler);
    const ids = result.source_readiness.map((r) => r.space_id);
    assert.equal(ids.length, 150);
    assert.equal(new Set(ids).size, 150);
    assert.ok(ids.includes('s010') && ids.includes('s140'));
    assert.equal(result.source_readiness_unavailable, false);
    assert.ok(requests >= 4);
}

async function staleMeshSuccessCannotCrossSession() {
    const h = createHarness();
    h.session.begin();
    const oldRequest = h.enqueueFetch();
    const pending = h.api.meshAdminAction('cancel', { pair_id: 'pair_x' });
    h.session.begin();
    oldRequest.resolve(response(200, { status: 'ok', pair_id: 'pair_x', state: 'cancelled' }));
    const result = await pending;
    assert.equal(result.status, 'error');
    assert.equal(result.message, 'Stale session');
}

// #1459: Analytics carries its scope in the fragment query; the scope is a history entry, not a navigation.
// #2118: the global Operations page is retired, so Analytics is the only route with a query.
function queryRoutesKeepTheirScopeInTheFragment() {
    const h = createHarness();
    const match = h.session.matchRoute;
    // Every other path keeps its previous matching, a question mark included.
    for (const hash of ['#/dashboard?x=1', '#/spaces?x=1', '#/consolidation?a=b', '#/audit?x', '#/access?x', '#/operator?x=1', '#/operator/backups?x=1',
        '#/operator/maintenance?x=1', '#/operator/configuration?x=1', '#/spaces/demo/memory/short?x=1', '#/mesh?x=1',
        '#/operator/operations/', '#/operator/operationsx', '#/operator/operations/x', '#/operator/Operations']) {
        assert.equal(match(hash).view, null, `${hash} is still unknown`);
        assert.equal(match(hash).normalize, undefined, `${hash} is not a moved route`);
    }
    assert.equal(match('#/spaces/demo?x=1').params.spaceId, 'demo?x=1', 'a Space id keeps absorbing a question mark, as before');
    for (const [hash, query] of [['#/analytics', ''], ['#/analytics?', ''], ['#/analytics?window=24h&space=a%2Fb', 'window=24h&space=a%2Fb']]) {
        const route = match(hash);
        assert.equal(route.view, 'analytics', hash);
        assert.deepEqual({ ...route.params }, { query }, `${hash}: the raw query reaches the view, undecoded`);
        assert.equal(route.raw, hash.slice(1));
    }
    for (const hash of ['#/analytics/', '#/analyticsx', '#/analytics/x', '#/Analytics']) assert.equal(match(hash).view, null, `${hash} is still unknown`);
    // Read-only sessions keep their read views; no Platform Ops view is one of them.
    assert.deepEqual([...h.session.readOnlyViews].sort(), ['analytics', 'dashboard', 'space-detail', 'spaces']);
    assert.equal(h.session.readOnlyViews.has('operator'), false);
    assert.equal(h.session.readOnlyViews.has('configuration'), false);

    // #2118: Platform Ops opens for operators only, whatever the space rights; a bookmark of a
    // retired page never mounts a global view.
    const dispatchAs = (identity, hash) => { h.session.setIdentity(identity); h.api.location.hash = hash; h.session.dispatch(); return h.api.location.hash; };
    const admin = { client_name: 'Alice', permissions: ['admin'] }, reader = { client_name: 'Reader', permissions: ['read'] };
    const manager = { client_name: 'Manager', permissions: ['read', 'write', 'manage'] }, writer = { client_name: 'Writer', permissions: ['write'] };
    const browserOperator = { client_name: 'Ops', auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['read'] };
    const browserMember = { client_name: 'Member', auth_mode: 'browser', permissions: ['read', 'write', 'manage'] };
    for (const identity of [reader, manager, writer, browserMember]) {
        for (const hash of ['#/operator/maintenance', '#/operator/configuration']) {
            assert.equal(dispatchAs(identity, hash), '#/dashboard', `${hash} stays closed to ${identity.client_name}`);
        }
        assert.equal(dispatchAs(identity, '#/operator'), '#/dashboard', `bare Operator route: ${identity.client_name} goes Home`);
        assert.equal(dispatchAs(identity, '#/operator/backups'), '#/spaces', 'the retired Backups page opens the Spaces list');
        assert.equal(dispatchAs(identity, '#/operator/operations?space=alpha&family=compaction'), '#/spaces/alpha/activity?family=compaction',
            'the retired Operations page opens the named space, whose own access check applies');
    }
    // Read-only sessions keep their allowlist for every other global view.
    for (const hash of ['#/consolidation', '#/audit']) assert.equal(dispatchAs(reader, hash), '#/dashboard', `${hash} stays closed to a read-only session`);
    assert.equal(dispatchAs(admin, '#/operator'), '#/operator/configuration', 'an operator lands on Configuration');
    assert.equal(dispatchAs(admin, '#/operator/configuration'), '#/operator/configuration');
    assert.equal(dispatchAs(admin, '#/operator/maintenance'), '#/operator/maintenance');
    assert.equal(dispatchAs(browserOperator, '#/operator/configuration'), '#/operator/configuration', 'a browser deployment operator keeps Configuration');
    assert.equal(dispatchAs(admin, '#/operator/operations'), '#/spaces', 'no global fallback, even for an administrator');
    // An unresolved identity is not redirected yet: dispatch runs again once it settles, and the server refuses meanwhile.
    assert.equal(dispatchAs({}, '#/operator/configuration'), '#/operator/configuration', 'an unsettled session waits for its identity');
    // #2118 R1-F2: while it waits (boot pending, or a failed boot that left an empty
    // identity), no Operator renderer runs and nothing reads; a settled operator mounts it.
    const h3 = createHarness();
    const operatorRenders = [];
    h3.session.views.register('configuration', () => operatorRenders.push('configuration'));
    h3.session.views.register('operator', (_container, params) => operatorRenders.push(params.tab));
    for (const hash of ['#/operator/configuration', '#/operator/maintenance']) {
        h3.session.setIdentity({}); h3.api.location.hash = hash; h3.session.dispatch();
        assert.equal(h3.api.location.hash, hash, `${hash}: the bookmark is kept while the identity is unresolved`);
        assert.deepEqual(operatorRenders, [], `${hash}: no Operator renderer runs on an unresolved identity`);
    }
    h3.session.setIdentity({ client_name: 'Alice', permissions: ['admin'] }); h3.session.dispatch();
    assert.deepEqual(operatorRenders, ['maintenance'], 'the dispatch after a settled operator identity mounts the held view');
    h3.session.setIdentity({ client_name: 'Manager', permissions: ['manage'] }); h3.api.location.hash = '#/operator/maintenance'; h3.session.dispatch();
    assert.equal(h3.api.location.hash, '#/dashboard', 'a settled non-operator is sent Home');
    assert.deepEqual(operatorRenders, ['maintenance'], 'and mounts nothing');

    // record(): a history entry for a scope change, never a dispatch, never twice.
    const h2 = createHarness();
    const renders = [];
    h2.session.views.register('analytics', (_container, params) => renders.push({ ...params }));
    h2.session.setIdentity({ client_name: 'Alice', permissions: ['admin'] });
    h2.api.location.hash = '#/analytics'; h2.session.dispatch();
    assert.equal(renders.length, 1);
    const router = h2.session.router;
    router.record('/analytics?window=24h');
    assert.deepEqual(h2.api.history.pushed, ['#/analytics?window=24h'], 'one history entry');
    assert.equal(h2.api.location.hash, '#/analytics?window=24h');
    assert.equal(renders.length, 1, 'the open page is not rendered again');
    assert.equal(router.current().view, 'analytics', 'the current route is still Analytics');
    assert.equal(router.current().raw, '/analytics?window=24h', 'and knows its scope');
    router.record('/analytics?window=24h');
    assert.equal(h2.api.history.pushed.length, 1, 'recording the scope already in the address adds nothing');
    router.record('/analytics');
    assert.deepEqual(h2.api.history.pushed, ['#/analytics?window=24h', '#/analytics'], 'the reset is its own entry');
    const epoch = router.epoch;
    router.record('/analytics?family=compaction');
    assert.equal(router.epoch, epoch, 'recording does not retire the mounted route');
    // #1872 / F7: replacement never pushes, re-dispatches or grows duplicates.
    const pushes = h2.api.history.pushed.length;
    router.record('/analytics?window=7d', { replace: true });
    assert.deepEqual(h2.api.history.replaced, ['#/analytics?window=7d'], 'replace changes the current history entry');
    assert.equal(h2.api.history.pushed.length, pushes, 'replacement never pushes a second entry');
    assert.equal(router.current().raw, '/analytics?window=7d');
    assert.equal(router.epoch, epoch); assert.equal(renders.length, 1);
    router.record('/analytics?window=7d', { replace: true });
    assert.equal(h2.api.history.replaced.length, 1, 'an identical replacement is also a no-op');
}

// #1458: the Platform Ops group follows the settled session, entry by entry.
function navigationFollowsTheSessionState() {
    const navOf = h => [...h.elements.sidebarNavOperator.innerHTML.matchAll(/data-nav="([^"]+)"/g)].map(match => match[1]);
    const primaryOf = h => [...h.elements.sidebarNav.innerHTML.matchAll(/data-nav="([^"]+)"/g)].map(match => match[1]);
    const settle = (h, identity) => { h.session.setIdentity(identity); h.session.setSidebarReady(true); };
    const admin = { client_name: 'Alice', permissions: ['admin'] };
    // #2118: the group is for operators only. Space rights (manage, write, read) are not operator authority,
    // and Operations and Backups now live in each space (Activity, Settings › Backups).
    const states = [
        ['settled admin', admin, ['configuration', 'maintenance']],
        ['settled browser operator', { client_name: 'Ops', auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['read', 'write'] }, ['configuration', 'maintenance']],
        ['settled read-only browser operator', { client_name: 'Ops', auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['read'] }, ['configuration']],
        ['settled manager', { client_name: 'Manager', permissions: ['manage'] }, []],
        ['settled write non-admin', { client_name: 'Writer', permissions: ['write'] }, []],
        ['settled read-only', { client_name: 'Reader', permissions: ['read'] }, []],
        ['settled browser member', { client_name: 'Member', auth_mode: 'browser', permissions: ['read', 'write', 'manage'] }, []],
    ];
    for (const [label, identity, expected] of states) {
        const h = createHarness();
        settle(h, identity);
        assert.deepEqual(navOf(h), expected, label);
        assert.equal(h.elements.sidebarOperatorGroup.hidden, expected.length === 0, `${label}: the group is shown only with entries`);
        assert.doesNotMatch(h.elements.sidebarNavOperator.innerHTML, /operator\/(operations|backups)/, `${label}: no retired entry`);
    }
    // A read-only session keeps no other Operator entry and no other primary entry than before.
    // #1459: Analytics is the last primary entry of every settled session.
    const reader = createHarness(); settle(reader, { client_name: 'Reader', permissions: ['read'] });
    assert.deepEqual(primaryOf(reader), ['dashboard', 'spaces', 'analytics']);
    const writer = createHarness(); settle(writer, admin);
    assert.equal(primaryOf(writer).at(-1), 'analytics');
    // Local deployment: a local declaration is not a deployment operator, so no Platform Ops (#2118).
    const local = createHarness();
    local.session.observeDeployment({ headers: { get: name => name === 'X-Hivemind-Mode' ? 'off' : '1' } });
    settle(local, { client_name: 'Local', caller_kind: 'local_declared', permissions: ['admin'] });
    assert.deepEqual(navOf(local), []);
    assert.deepEqual(primaryOf(local), ['dashboard', 'spaces', 'consolidation', 'analytics'], 'a settled local declaration keeps Analytics (#1459)');
    assert.equal(local.elements.sidebarOperatorGroup.hidden, true);
    // Unsettled: no operator entry and no group, whoever the identity will turn out to be.
    for (const identity of [admin, { client_name: 'Reader', permissions: ['read'] }, null]) {
        const h = createHarness();
        h.session.setIdentity(identity);
        h.session.buildSidebar();
        assert.deepEqual(navOf(h), [], 'unsettled');
        assert.deepEqual(primaryOf(h), ['dashboard', 'spaces'], 'unsettled: Home and Spaces only (#1459)');
        assert.equal(h.elements.sidebarOperatorGroup.hidden, true, 'unsettled: the group is hidden');
    }
    const unsettledLocal = createHarness();
    unsettledLocal.session.observeDeployment({ headers: { get: name => name === 'X-Hivemind-Mode' ? 'off' : '1' } });
    unsettledLocal.session.setIdentity({ client_name: 'Local', caller_kind: 'local_declared', permissions: ['admin'] });
    unsettledLocal.session.buildSidebar();
    assert.deepEqual(navOf(unsettledLocal), []); assert.equal(unsettledLocal.elements.sidebarOperatorGroup.hidden, true);
    // Wiped: a settled session that is invalidated loses its entries before anything else paints.
    for (const [label, identity] of [['admin', admin], ['browser operator', { client_name: 'Ops', auth_mode: 'browser', operator_scope: 'deployment_operator', permissions: ['read'] }]]) {
        const h = createHarness();
        settle(h, identity);
        assert.ok(navOf(h).length, `${label} had entries`);
        h.session.showLogin('Signed out');
        assert.deepEqual(navOf(h), [], `${label} wiped`);
        assert.deepEqual(primaryOf(h), ['dashboard', 'spaces'], `${label} wiped: Home and Spaces only`);
        assert.equal(h.elements.sidebarOperatorGroup.hidden, true, `${label} wiped: the group is hidden`);
    }
}

function portalRoutesUseTheRealRouter() {
    const h = createHarness();
    const match = h.session.matchRoute;
    for (const tier of ['short', 'mid']) {
        const route = match(`#/spaces/demo/memory/${tier}`);
        assert.equal(route.view, 'space-detail');
        assert.equal(route.params.spaceId, 'demo');
        assert.equal(route.params.tab, 'memory');
        assert.equal(route.params.tier, tier);
    }
    for (const tab of ['consolidation', 'rules', 'access', 'backups', 'maintenance']) {
        assert.equal(match(`#/spaces/demo/${tab}`).params.tab, tab);
    }
    // #1693: LONG keeps the long-memory panels; the catalogue and the jobs belong to the Documents tab.
    for (const panel of ['overview', 'ontology', 'graph', 'pending']) {
        const route = match(`#/spaces/demo/long/${panel}`);
        assert.equal(route.params.panel, panel);
        assert.equal(route.params.tab, 'long');
    }
    for (const panel of ['documents', 'jobs', 'graph', 'overview']) {
        const route = match(panel === 'documents' ? '#/spaces/demo/documents' : `#/spaces/demo/documents/${panel}`);
        assert.equal(route.params.panel, panel);
        assert.equal(route.params.tab, 'documents');
        assert.equal(route.normalize, undefined, `documents/${panel} is canonical`);
    }
    assert.equal(match('#/spaces/demo/documents/unknown').view, null, 'an unknown Documents panel is not a route');
    for (const [moved, destination] of [['documents', '#/spaces/demo/documents'], ['jobs', '#/spaces/demo/documents/jobs']]) {
        assert.equal(match(`#/spaces/demo/long/${moved}`).normalize, destination, `long/${moved} redirects to the Documents tab`);
    }
    for (const [old, canonical] of [
        ['', '/memory/short'], ['/short', '/memory/short'],
        ['/mid', '/memory/mid'], ['/long', '/long/overview'],
        ['/long/documents', '/documents'], ['/long/jobs', '/documents/jobs'],
    ]) {
        h.api.location.hash = '#/spaces/demo' + old;
        h.session.dispatch();
        assert.equal(h.api.location.hash, '#/spaces/demo' + canonical);
    }
    assert.equal(match('#/spaces/%zz/memory/short').view, null);
    assert.equal(match('#/spaces/a%2Fb/memory/short').params.spaceId, 'a/b', 'invalid decoded IDs reach the view guard');
    for (const path of ['memory/nope', 'long/nope', 'rules/extra', 'backups/', 'memory/short?token=x']) {
        assert.equal(match('#/spaces/demo/' + path).view, null);
    }
    for (const [path, view] of [['/consolidation/demo', 'consolidation'], ['/operator/maintenance', 'operator'], ['/audit', 'audit']]) {
        assert.equal(match('#' + path).view, view);
    }
    // #2118: the global Backups and Operations pages are retired. An old bookmark opens the space
    // the query names (its own access check applies there) or the Spaces list, never a global view.
    for (const [old, destination] of [
        ['/operator/backups', '#/spaces'],
        ['/operator/operations', '#/spaces'],
        ['/operator/operations?window=30d', '#/spaces'],
        ['/operator/operations?space=demo', '#/spaces/demo/activity'],
        ['/operator/operations?space=demo&family=consolidation&outcome=failed', '#/spaces/demo/activity?family=consolidation'],
        ['/operator/operations?family=long_document&space=demo', '#/spaces/demo/activity?source=documents&family=indexing'],
        ['/operator/operations?space=demo&family=long_archive', '#/spaces/demo/activity?family=capture'],
        ['/operator/operations?space=demo&family=short', '#/spaces/demo/activity'],
        ['/operator/operations?space=demo&space=other', '#/spaces'],
        ['/operator/operations?space=..%2Fx', '#/spaces'],
        ['/operator/operations?space=%zz', '#/spaces'],
        ['/operator/operations?space=' + 'a'.repeat(1100), '#/spaces'],
        ['/operator/operations?space=demo&window=' + 'b'.repeat(1100), '#/spaces'],
    ]) {
        const route = match('#' + old);
        assert.equal(route.view, null, `${old} is no longer a view`);
        assert.equal(route.normalize, destination, `${old} opens ${destination}`);
    }
}

const freshHealth = value => ({checked_at:new Date().toISOString(),expires_at:new Date(Date.now()+90000).toISOString(),freshness:"fresh",...value});

async function headerHealthIsBoundedAutomaticAndSessionBound() {
    // §18.3 (#699): GET /health at session start and on explicit Refresh only.
    const h = createHarness();
    h.session.begin();
    h.session.setIdentity({ client_name: 'reader', permissions: ['read'] });
    const ok = h.enqueueFetch();
    const first = h.session.refreshHealth();
    const read = h.session.refreshHealth();
    assert.equal(h.fetches.length, 1, 'concurrent reads share one request');
    assert.equal(h.fetches[0].url, '/health');
    assert.equal(h.elements.portalHealth.textContent, 'Checking services…');
    ok.resolve(response(200, freshHealth({ status: 'healthy', version: '1.7.0', services: { s3: { status: 'ok' }, llmaas: { status: 'ok' } } })));
    await Promise.all([first, read]); await flushTasks();
    assert.match(h.elements.portalHealth.innerHTML, /Storage · Inference healthy/);
    assert.match(h.elements.portalHealth.innerHTML, /Checked /);
    assert.equal(h.elements.headerVersion.textContent, 'v1.7.0');
    const down = h.enqueueFetch();
    const downRead = h.session.refreshHealth();
    down.resolve(response(503, freshHealth({ status: 'unhealthy', services: { s3: { status: 'error', message: 'S3 unreachable' }, llmaas: { status: 'ok' } } })));
    await downRead;
    assert.match(h.elements.portalHealth.innerHTML, /Services unhealthy/);
    assert.match(h.elements.portalHealth.innerHTML, /Storage Error/);
    assert.match(h.elements.portalHealth.innerHTML, /Inference OK/);
    const broken = h.enqueueFetch();
    const brokenRead = h.session.refreshHealth();
    broken.reject(new Error('transport failed'));
    await brokenRead;
    assert.match(h.elements.portalHealth.innerHTML, /Health unavailable/);
    assert.doesNotMatch(h.elements.portalHealth.innerHTML, /healthy/i, 'a failed read never keeps a previous state');
    for (const body of [freshHealth({ status: 'fine' }), { version: '<img>' }, 'not json']) {
        const odd = h.enqueueFetch();
        const oddRead = h.session.refreshHealth();
        odd.resolve(typeof body === 'string' ? { status: 200, headers: { get: () => null }, async json() { throw new SyntaxError(body); } } : response(200, body));
        await oddRead;
        assert.match(h.elements.portalHealth.innerHTML, /Health unavailable/);
    }
    assert.equal(h.elements.headerVersion.textContent, 'v1.7.0', 'an invalid version is never painted');
    const late = h.enqueueFetch();
    const lateRead = h.session.refreshHealth();
    h.session.showLogin();
    late.resolve(response(200, freshHealth({ status: 'healthy' })));
    await lateRead;
    assert.equal(h.elements.portalHealth.textContent, 'Services not checked', 'logout resets the banner');
    assert.doesNotMatch(h.elements.portalHealth.innerHTML, /Storage · Inference healthy/, 'a late read cannot paint after logout');
    assert.ok(h.fetches.every(item => item.url === '/health'), 'the header never calls system_health');
}

async function healthCacheReadsAreSingleFlight() {
    const h=createHarness(); h.session.begin();
    const pageLoad=h.enqueueFetch();
    const first=h.session.readPublicHealth(), second=h.session.readPublicHealth();
    assert.equal(first,second); assert.equal(h.fetches.length,1);
    pageLoad.resolve(response(200,{})); await Promise.all([first,second]);
    h.session.setIdentity({client_name:'writer',permissions:['read','write']});
    const pending=h.enqueueFetch();
    const a=h.session.refreshHealth(),b=h.session.refreshHealth();
    assert.equal(a,b);assert.equal(h.fetches.length,2);
    assert.ok(h.fetches[1].options.signal instanceof AbortSignal, 'authorized cached reads carry the same bounded AbortSignal');
    pending.resolve(response(200,freshHealth({status:'healthy'})));await Promise.all([a,b]);
}

async function sessionStartReadsHealthOnce() {
    const h = createHarness();
    h.session.begin();
    const whoami = h.enqueueFetch();
    const health = h.enqueueFetch();
    const mesh = h.enqueueFetch();
    const boot = h.session.boot();
    whoami.resolve(response(200, { status: 'ok', client_name: 'admin', permissions: ['admin'] }));
    await flushTasks(); await flushTasks();
    assert.deepEqual(h.fetches.map(item => item.url), ['/api/tool', '/api/tool', '/api/admin/mesh/availability'], 'session start reads the existing authorized cached health');
    mesh.resolve(response(404, {}));
    assert.equal(h.elements.portalCheckServices.hidden, true, 'retired manual control stays absent');
    health.resolve(response(200, freshHealth({ status: 'degraded', services: { s3: { status: 'ok' }, llmaas: { status: 'warning' } } })));
    await boot; await flushTasks();
    assert.match(h.elements.portalHealth.innerHTML, /Services degraded/);
    assert.match(h.elements.portalHealth.innerHTML, /Inference Warning/);
}

async function explicitRefreshReadsHealthAndNonAdminsHaveNoCheck() {
    const h = createHarness();
    const handlers = {};
    h.elements.portalOrigin = element();
    h.elements.portalRefresh = element({ addEventListener(type, fn) { handlers[type] = fn; } });
    for (const id of ['portalAutoEnabled', 'portalInterval', 'portalAutoControl', 'portalIntervalControl', 'portalFreshness']) h.elements[id] = element();
    h.session.wireControls();
    h.session.begin();
    const whoami = h.enqueueFetch();
    const start = h.enqueueFetch();
    const boot = h.session.boot();
    whoami.resolve(response(200, { status: 'ok', client_name: 'writer', permissions: ['read', 'write'] }));
    await flushTasks(); await flushTasks();
    start.resolve(response(200, { status: 'healthy' }));
    await boot; await flushTasks();
    assert.equal(h.elements.portalCheckServices.hidden, true, 'non-admins are not offered Check services');
    assert.equal(h.elements.portalCheckServices.disabled, true);
    const before = h.fetches.length;
    const refresh = h.enqueueFetch();
    handlers.click();
    assert.deepEqual(h.fetches.slice(before).map(item => item.url), ['/api/tool'], 'explicit Refresh reads the existing authorized cache');
    refresh.resolve(response(200, freshHealth({ status: 'degraded', services: { s3: { status: 'ok' }, llmaas: { status: 'error' } } })));
    await flushTasks(); await flushTasks();
    assert.match(h.elements.portalHealth.innerHTML, /Inference Error/);
    assert.equal(h.fetches.filter(item => (item.options?.body || '').includes('system_health')).length, 2, 'write-tier cache admission already exists');
}

portalRoutesUseTheRealRouter();
queryRoutesKeepTheirScopeInTheFragment();
navigationFollowsTheSessionState();
await explicitRefreshReadsHealthAndNonAdminsHaveNoCheck();
await headerHealthIsBoundedAutomaticAndSessionBound();
await healthCacheReadsAreSingleFlight();
await sessionStartReadsHealthOnce();
await current401InvalidatesSynchronously();
await stale401CannotWipeNewerSession();
await staleSuccessCannotCrossSession();
await staleNetworkFailureCannotCrossSession();
await staleBodyFailureCannotCrossSession();
await staleWhoamiCannotRestoreIdentityOrDom();
await logoutInvalidatesBeforeNetworkCompletes();
await supersededLoginCannotBoot();
await staleInitialProbeCannotUndoManualLogin();
contextExposesGeneration();
await staleMesh401CannotWipeNewerSession();
await staleMeshSuccessCannotCrossSession();
await meshStatusFollowsTheSourceCursor();
await meshStatusFollowsMoreThanSixteenPages();
await meshStatusRestartsWhenTheInventoryChanges();
await meshStatusRestartsWhenUnfinishedPrefixesCommit();
console.log('admin session generation runtime: ok');
