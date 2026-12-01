/**
 * P10-4 (#192) Mesh view — RUNTIME regression harness.
 *
 * Dependency-free `node:vm` runner (no jsdom, no npm install) following the
 * exact idiom of tests/js/admin_space_delete_runtime.mjs: build faithful hand-written shell
 * stubs, run the REAL shipped view source in a VM, and drive it purely through
 * the frozen shell surface (registerAction handlers, the views published to
 * HivemindLegacyHost.meshWorkspace and their dialog callbacks, route mounts,
 * AdminRouter.epoch) — never the IIFE's private closures, exactly as the React
 * workspace does (#1875). Join keeps its legacy fallback here: `document` is
 * DOM-faithful and renders HTML into fake elements keyed by the `id="..."`
 * attributes it actually contains, so a markup/ID drift surfaces as a null
 * read, not a phantom green.
 *
 * SCENARIOS
 *   A actionsFor() end-to-end through the published workspace: a fixture with
 *     several (role, state) pairings, including a blocked_recovery with a
 *     recorded next_action, offers exactly the right actions per row, once.
 *   B Mesh unavailable (meshAdminStatus() resolves null) renders an honest
 *     unavailable state, never a fabricated pairing table.
 *   C Non-admin identity never calls meshAdminStatus() at all (render-time
 *     gate, defense-in-depth against a stale/forged data-action element).
 *   D Create invitation -> one-time invitation-code display -> full teardown
 *     on both explicit acknowledge AND dismissal via a close-modal control
 *     (mirrors the Access view's one-time-secret contract, T5).
 *   E Nav lock: a hash change away from the locked route while the invitation
 *     code is displayed is reverted.
 *   F Destructive action (evict) requires the typed confirmation to equal the
 *     pairing's space_id.
 *   G A stale continuation (route navigated away while the action request was
 *     in flight) drops its effect — no toast, no refresh.
 *   O–R Authoritative source readiness, neutral typed/quiesced preparation,
 *     no auto-invite, route/modal/session preflight staleness, exact resume,
 *     and a no-retry server stale-token refusal.
 *   W Bounded diagnostic pairing/session slices are rendered as explicitly
 *     truncated, never as exhaustive counts or fabricated empty history.
 *   AK Route selection: members read once for the selected space only, owned
 *     force-evict, invalid id refused without a read, callbacks only.
 *   X Unavailable source readiness hides only source actions while preserving
 *     pairing history and recovery controls, with safe bounded copy.
 *   U, Y–AC #604 Join: server preview only (never the secret), create-on-
 *     accept with the signed space id, create/accept failure split, latest-
 *     code-only review, bounded 30 s / 15 min approval watch stopped by route,
 *     logout, session or close, single enrollment, no automatic retry.
 *
 * Contract: DESIGN/hivemind/P10_DESIGN_PACK.md §4 (three-action flow, one-time
 * secret display/teardown, purpose-specific confirmation), P10_THREAT_MODEL.md T5/T15.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const viewPath = process.argv[2];
assert.ok(viewPath, 'views-mesh.js path is required');
const source = fs.readFileSync(viewPath, 'utf8');

function deferred() {
    let resolve, reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
}

function flushTasks() {
    return new Promise(resolve => setImmediate(resolve));
}

function sourceEntry(spaceId, state, overrides = {}) {
    const base = {
        space_id: spaceId,
        state,
        source_ready: state === 'ready',
        source_initializable: state === 'local_only_can_prepare' || state === 'preparing',
        resumable: state === 'preparing',
        can_create_invitation: state === 'ready',
        reason_code: state,
        message: state === 'ready' ? 'Ready to create an invitation.' : 'Preparation is available.',
        state_token: (spaceId.charCodeAt(0).toString(16) || 'a').padStart(2, '0').repeat(32).slice(0, 64),
    };
    return { ...base, ...overrides };
}

function statusWithSources(entries, overrides = {}) {
    return {
        status: 'ok', enabled: true, healthy: true, display_name: 'peer-a',
        public_url: 'https://a.test', fingerprint: 'hm1:' + 'a'.repeat(64), pairings: [],
        source_readiness: entries,
        eligible_spaces: entries
            .filter(entry => entry.can_create_invitation === true)
            .map(entry => entry.space_id),
        ...overrides,
    };
}

function classList(initial = []) {
    const values = new Set(initial);
    return {
        add(v) { values.add(v); },
        remove(v) { values.delete(v); },
        contains(v) { return values.has(v); },
    };
}

function makeElement(extra = {}) {
    return Object.assign({
        innerHTML: '',
        textContent: '',
        value: '',
        checked: false,
        hidden: false,
        isConnected: true,
        disabled: false,
        style: {},
        classList: classList(),
        dataset: {},
        _click: [],
        _listeners: Object.create(null),
        focus() {},
        select() {},
        setAttribute(k, v) { this[k] = v; },
        removeAttribute(k) { delete this[k]; },
        addEventListener(type, fn) {
            if (!this._listeners[type]) this._listeners[type] = [];
            this._listeners[type].push(fn);
            if (type === 'click') this._click.push(fn);
        },
        dispatch(type) {
            let result;
            (this._listeners[type] || []).forEach(fn => { result = fn({ target: this }); });
            return result;
        },
        removeEventListener() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
        appendChild() {},
        removeChild() {},
    }, extra);
}

// Byte-identical to the shipped shell's pinned esc() (admin-app.js) — including
// its non-coercing (s||'') guard, deliberately NOT lenient like String(v ?? '').
// A stub that tolerates numbers/objects the real esc() would throw on is
// exactly the gap that let a real esc(nonString) regression ship undetected.
function esc(s) {
    return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
}

function createHarness() {
    let epoch = 1;
    let sessionGeneration = 1;
    let refreshCount = 0;
    let hash = '#/mesh';
    const LOCKED_PREFIX = '#/mesh';

    const modals = [];
    const published = []; // every frozen view views-mesh.js published to the workspace surface
    const toasts = [];
    const toolCalls = [];
    const meshActionCalls = [];
    const hashListeners = [];
    const actions = {};
    const views = {};

    const closeControls = [makeElement({ dataset: { action: 'close-modal' } }), makeElement({ dataset: { action: 'close-modal' } })];
    const adminModal = makeElement({
        style: { display: 'none' },
        querySelectorAll(sel) { return sel.includes('close-modal') ? closeControls.slice() : []; },
    });
    const loginOverlay = makeElement({ classList: classList(['hidden']) });

    let modalEls = Object.create(null);
    let contentEls = Object.create(null);
    function renderModalBody(body) {
        const map = Object.create(null);
        const re = /id="([^"]+)"[^>]*>([^<]*)/g;
        let m;
        while ((m = re.exec(body)) !== null) {
            if (map[m[1]]) continue;
            const el = makeElement();
            el.textContent = m[2];
            el.innerHTML = m[2];
            map[m[1]] = el;
        }
        modalEls = map;
    }
    function renderContent(html) {
        const map = Object.create(null);
        const re = /id="([^"]+)"([^>]*)>([^<]*)/g;
        let m;
        while ((m = re.exec(html)) !== null) {
            if (map[m[1]]) continue;
            const el = makeElement({ disabled: /\sdisabled(?:\s|$)/.test(m[2]) });
            el.textContent = m[3];
            el.innerHTML = m[3];
            map[m[1]] = el;
        }
        contentEls = map;
    }
    function getEl(id) {
        if (id === 'adminModal') return adminModal;
        if (id === 'loginOverlay') return loginOverlay;
        if (id === 'content') return contentEl;
        return contentEls[id] || modalEls[id] || null;
    }

    const hashQueue = [];
    function flushHashQueue() {
        let guard = 0;
        while (hashQueue.length) {
            assert.ok(++guard < 50, 'hashchange revert loop did not terminate');
            hashQueue.shift()();
        }
    }
    const location = {
        get hash() { return hash; },
        set hash(v) {
            if (v === hash) return;
            hash = v;
            hashQueue.push(() => hashListeners.forEach(fn => fn()));
        },
    };

    const contentEl = makeElement();
    let contentHtml = '';
    Object.defineProperty(contentEl, 'innerHTML', {
        get() { return contentHtml; },
        set(value) { contentHtml = String(value); renderContent(contentHtml); },
    });

    const documentStub = {
        getElementById(id) { return getEl(id); },
        _listeners: Object.create(null),
        addEventListener(type, fn) {
            if (!this._listeners[type]) this._listeners[type] = [];
            this._listeners[type].push(fn);
        },
        dispatchEvent(event) { (this._listeners[event.type] || []).forEach(fn => fn(event)); },
        querySelectorAll(sel) { return sel.includes('close-modal') ? closeControls.slice() : []; },
        querySelector() { return null; },
        createElement() { return makeElement(); },
        body: makeElement(),
    };
    const windowStub = { addEventListener(type, fn) { if (type === 'hashchange') hashListeners.push(fn); }, removeEventListener() {} };

    // The host's disposable route mount (#1875): a new route render disposes
    // the previous one, whose abort signal releases the workspace view.
    let routeMount = null;
    function nextRouteMount({ keepMount = false } = {}) {
        const previous = routeMount;
        const listeners = [];
        routeMount = {
            signal: {
                aborted: false,
                addEventListener(type, fn) { if (type === 'abort') listeners.push(fn); },
            },
            abort() {
                if (this.signal.aborted) return;
                this.signal.aborted = true;
                listeners.splice(0).forEach(fn => fn());
            },
        };
        if (previous && !keepMount) previous.abort();
        return routeMount;
    }

    function openShellModal(title, body, verb, onConfirm) {
        adminModal.style.display = '';
        closeControls.forEach(c => { c.disabled = false; c._click = []; });
        renderModalBody(body || '');
        if (verb) modalEls.modalConfirmBtn = makeElement({ textContent: verb });
        modals.push({ title, body: body || '', verb, onConfirm });
    }

    let identity = { client_name: 'admin-1', permissions: ['admin'] };
    let meshStatusResponse = null; // set per-scenario
    let meshStatusCalls = 0;
    let meshStatusAutoResolve = true; // false lets a scenario hold a status reload pending
    let meshStatusQueue = []; // FIFO of deferreds, only populated while auto-resolve is off
    let meshMembersResponse = { status: 'ok', space_id: 'demo', membership_epoch: 3, members: [] }; // set per-scenario
    let meshActionQueue = []; // FIFO of deferreds, only populated while auto-resolve is off
    let meshActionAutoResolve = true; // default: resolve immediately with a canned response
    const meshActionResponses = new Map();
    let spaceListResponse = { status: 'ok', spaces: [{ space_id: 'demo' }, { space_id: 'other' }] };
    let spaceListAutoResolve = true;
    const spaceListQueue = [];
    // #604 Join: deterministic clock/timers and the two read-only endpoints.
    let nowMs = 1_800_000_000_000;
    let timerSeq = 0;
    const timers = new Map();
    const previewCalls = [];
    const previewQueue = [];
    let previewAutoResolve = true;
    let previewResponse = null;
    const approvalCalls = [];
    let approvalResponse = null;
    let spaceCreateResponse = { status: 'created', space_id: 'meshspace' };
    class FakeDate extends Date {
        constructor(...args) { super(...(args.length ? args : [nowMs])); }
        static now() { return nowMs; }
    }

    function defaultMeshActionResponse(action, args) {
        if (meshActionResponses.has(action)) return meshActionResponses.get(action);
        if (action === 'invitation') {
            return {
                status: 'ok', pair_id: 'pair_new', secret: 'SECRET-VALUE-XYZ',
                invitation: 'SIGNED_INVITATION_B64', source_endpoint: 'https://a.test',
                source_fingerprint: 'hm1:' + 'a'.repeat(64),
            };
        }
        return { status: 'ok', pair_id: args.pair_id, state: 'active' };
    }

    const context = {
        console,
        window: windowStub,
        document: documentStub,
        CustomEvent: class CustomEvent { constructor(type, options = {}) { this.type = type; this.detail = options.detail; } },
        location,
        navigator: {},
        cache: { spaces: [] },
        btoa: globalThis.btoa,
        atob: globalThis.atob,
        esc,
        icon: () => '',
        pageHeader: (t, a) => `H:${esc(t)}${a || ''}`,
        panel: b => `P:${b}`,
        dataTable: (h, r) => `T:${r}`,
        pill: (k, l) => `<span data-pill="${esc(k)}">${esc(l)}</span>`,
        statusDot: (sev, l) => `DOT:${esc(sev)}:${esc(l)}`,
        copyable: (full, shown) => `C:${esc(shown !== undefined ? shown : full)}`,
        monoBlock: b => `M:${b}`,
        truncateMiddle: (s) => String(s),
        stateEmpty: o => `EMPTY:${(o && o.title) || ''}`,
        stateError: o => `ERR:${(o && o.title) || ''}${(o && o.message) ? ':' + o.message : ''}`,
        stateUnavailable: r => `NA:${r}`,
        stateLoading: l => `LOADING:${l || ''}`,
        serverMessage: msg => (msg ? `SM:${esc(String(msg))}` : ''),
        renderTimestamp: iso => `TS:${esc(iso)}`,
        showModal: openShellModal,
        // The React bootstrap's Mesh owners: the workspace surface records
        // what the controller publishes; Join keeps its legacy fallback here.
        HivemindLegacyHost: {
            meshWorkspace: { external: () => true, publish(view) { published.push(view); } },
            meshJoin: { external: () => false, render() {}, sync() {} },
        },
        showDestructiveModal(opts) { openShellModal(opts.title, opts.bodyHtml, opts.verb, opts.onConfirm); modals[modals.length - 1].typedConfirmation = opts.typedConfirmation; },
        closeModal() { adminModal.style.display = 'none'; },
        showToast(kind, text) { toasts.push({ kind, text }); },
        registerAction(name, fn) { actions[name] = fn; },
        AdminRouter: {
            get epoch() { return epoch; },
            refresh() { refreshCount += 1; epoch += 1; },
            go(path) { location.hash = '#' + path; },
            current() {
                if (hash === '#/mesh/join/invitation' || hash.startsWith('#/mesh/join/invitation/')) {
                    const returnToSpaceId = hash.split('/')[4];
                    return {
                        view: 'mesh-join',
                        params: returnToSpaceId ? { returnToSpaceId } : {},
                        raw: hash.slice(1),
                    };
                }
                if (hash === '#/mesh') return { view: 'mesh', params: {}, raw: hash.slice(1) };
                if (hash.startsWith('#/mesh/')) return { view: 'mesh-detail', params: { spaceId: decodeURIComponent(hash.slice('#/mesh/'.length)) }, raw: hash.slice(1) };
                return { view: hash.slice(2).split('/')[0] || null, params: {}, raw: hash.slice(1) };
            },
        },
        AdminViews: { register(name, fn) { views[name] = fn; } },
        _ctx: () => ({ identity, epoch, sessionGeneration, caches: context.cache }),
        callTool(tool, args) {
            toolCalls.push({ tool, args });
            if (tool === 'space_list') {
                if (spaceListAutoResolve) return Promise.resolve(spaceListResponse);
                const d = deferred();
                spaceListQueue.push(d);
                return d.promise;
            }
            if (tool === 'space_create') {
                return Promise.resolve(typeof spaceCreateResponse === 'function' ? spaceCreateResponse(args) : spaceCreateResponse);
            }
            return Promise.resolve({ status: 'error' });
        },
        setTimeout(fn, ms) { timerSeq += 1; timers.set(timerSeq, { at: nowMs + Math.max(0, ms || 0), fn }); return timerSeq; },
        clearTimeout(id) { timers.delete(id); },
        Date: FakeDate,
        meshAdminInvitationPreview(invitation, sourceEndpoint, ...rest) {
            previewCalls.push({ invitation, sourceEndpoint, extra: rest.length });
            const response = typeof previewResponse === 'function' ? previewResponse(invitation) : previewResponse;
            if (previewAutoResolve) return Promise.resolve(response);
            const d = deferred();
            previewQueue.push(d);
            return d.promise;
        },
        meshAdminApproval(pairId) {
            approvalCalls.push(pairId);
            return Promise.resolve(typeof approvalResponse === 'function' ? approvalResponse(pairId) : approvalResponse);
        },
        meshAdminStatus() {
            meshStatusCalls += 1;
            if (meshStatusAutoResolve) return Promise.resolve(meshStatusResponse);
            const d = deferred();
            meshStatusQueue.push(d);
            return d.promise;
        },
        meshAdminMembers() { return Promise.resolve(meshMembersResponse); },
        meshAdminAction(action, args) {
            meshActionCalls.push({ action, args });
            if (meshActionAutoResolve) return Promise.resolve(defaultMeshActionResponse(action, args));
            const d = deferred();
            meshActionQueue.push(d);
            return d.promise;
        },
    };

    vm.createContext(context);
    context.window.addEventListener('hashchange', () => { epoch += 1; });
    vm.runInContext(source, context, { filename: viewPath });
    assert.equal(typeof views['mesh'], 'function', 'views-mesh.js must register the mesh view');
    assert.equal(typeof views['mesh-detail'], 'function', 'views-mesh.js must register the mesh-detail view');
    assert.equal(typeof views['mesh-join'], 'function', 'views-mesh.js must register the guided Join route');

    return {
        location, modals, toasts, toolCalls, meshActionCalls, contentEl,
        setIdentity(v) { identity = v; },
        setSessionGeneration(v) {
            sessionGeneration = v;
            documentStub.dispatchEvent({ type: 'portal:session-generation-change', detail: { generation: v } });
        },
        setStatusResponse(v) { meshStatusResponse = v; },
        setStatusAutoResolve(v) { meshStatusAutoResolve = v; },
        setMembersResponse(v) { meshMembersResponse = v; },
        meshStatusCallCount() { return meshStatusCalls; },
        refreshCallCount() { return refreshCount; },
        bumpEpoch() { epoch += 1; },
        navigateSilently(path) { hash = '#' + path; },
        navigate(path) { location.hash = '#' + path; flushHashQueue(); },
        // A real navigation through the router: the hash changes (a navigation
        // lock may revert it), then the route that finally holds the hash is
        // rendered and the previous route mount is disposed.
        leave(path) {
            location.hash = '#' + path;
            flushHashQueue();
            if (hash === '#/mesh') this.renderOverview();
            else if (hash.startsWith('#/mesh/')) this.renderDetail(decodeURIComponent(hash.slice('#/mesh/'.length)));
            else if (routeMount) routeMount.abort();
        },
        // keepMount: render without disposing the previous route mount, to
        // reach the controller's click-time guards behind a still-open dialog.
        renderOverview(options) {
            location.hash = '#/mesh';
            flushHashQueue();
            views['mesh'](contentEl, {}, { epoch, identity, sessionGeneration, caches: context.cache, mount: nextRouteMount(options) });
        },
        renderJoinPage(returnToSpaceId = '') {
            location.hash = '#/mesh/join/invitation' + (returnToSpaceId ? '/' + encodeURIComponent(returnToSpaceId) : '');
            flushHashQueue();
            views['mesh-join'](contentEl, returnToSpaceId ? { returnToSpaceId } : {}, { epoch, identity, sessionGeneration, caches: context.cache, mount: nextRouteMount() });
        },
        renderDetail(spaceId, options) {
            hash = '#/mesh/' + encodeURIComponent(spaceId);
            views['mesh-detail'](contentEl, { spaceId }, { epoch, identity, sessionGeneration, caches: context.cache, mount: nextRouteMount(options) });
        },
        lastModal() { return modals[modals.length - 1]; },
        published,
        // The current workspace view (the last publication with a mount) and its dialog.
        view() { const last = published[published.length - 1]; return last && last.mount ? last : null; },
        dialog() { const view = this.view(); return view ? view.dialog : null; },
        // What React does with the secret dialog's empty code node.
        bindSecretNode() { const node = makeElement(); this.dialog().bindCode(node); return node; },
        setMeshActionAutoResolve(v) { meshActionAutoResolve = v; },
        setMeshActionResponse(action, payload) { meshActionResponses.set(action, payload); },
        settleLastAction(payload) { meshActionQueue[meshActionQueue.length - 1].resolve(payload); },
        failLastAction(error) { meshActionQueue[meshActionQueue.length - 1].reject(error); },
        setSpaceListResponse(payload) { spaceListResponse = payload; },
        setSpaceListAutoResolve(v) { spaceListAutoResolve = v; },
        settleLastSpaceList(payload) { spaceListQueue[spaceListQueue.length - 1].resolve(payload); },
        flushHashQueue,
        refreshJoinPage() { documentStub.dispatchEvent({ type: 'portal:mesh-join-refresh' }); },
        previewCalls, approvalCalls,
        setPreviewResponse(v) { previewResponse = v; },
        setPreviewAutoResolve(v) { previewAutoResolve = v; },
        settlePreview(index, payload) { previewQueue[index].resolve(payload); },
        setApprovalResponse(v) { approvalResponse = v; },
        setSpaceCreateResponse(v) { spaceCreateResponse = v; },
        pendingTimers() { return timers.size; },
        async advance(ms) {
            const end = nowMs + ms;
            for (;;) {
                let next = null;
                for (const [id, t] of timers) if (t.at <= end && (!next || t.at < next[1].at)) next = [id, t];
                if (!next) break;
                timers.delete(next[0]);
                nowMs = next[1].at;
                next[1].fn();
                await flushTasks();
            }
            nowMs = end;
            await flushTasks();
        },
        el: getEl,
        act(name, data) { actions[name](data || {}); },
        closeControlsEnabled() { const dialog = this.dialog(); return !!dialog && dialog.dismissible === true; },
        // An explicit dismissal (close control, Cancel or Escape) of the open
        // workspace dialog, or Join's return link to the workspace.
        closeViaControl() {
            const dialog = this.dialog();
            if (dialog) {
                if (!dialog.dismissible) return false;
                dialog.dismiss();
                return true;
            }
            if (hash === '#/mesh/join/invitation') {
                location.hash = '#/mesh';
                flushHashQueue();
                views['mesh'](contentEl, {}, { epoch, identity, sessionGeneration, caches: context.cache, mount: nextRouteMount() });
                return true;
            }
            return false;
        },
    };
}

// #1875: the workspace is a published view. These helpers read it the way
// React does: rows, their action hooks and the selected space's detail.
// Values built in the VM realm compare by content, not by prototype.
const plain = value => JSON.parse(JSON.stringify(value));
function same(actual, expected, message) { assert.deepEqual(plain(actual), plain(expected), message); }
function actionKeys(row) { return row ? row.actions.map(action => action.key) : []; }
function attentionRow(view, pairId) { return view.attention.find(row => row.pairId === pairId) || null; }
function selectedPairing(view, pairId) { return view.selected.pairings.find(row => row.pairId === pairId) || null; }
function everyActionKey(view) {
    const rows = [...view.attention, ...(view.selected && !view.selected.invalid ? view.selected.pairings : [])];
    const members = view.selected && view.selected.members && view.selected.members.rows ? view.selected.members.rows : [];
    return [...rows.flatMap(actionKeys), ...members.filter(member => member.evictPairId).map(() => 'force-evict-member')];
}
function noMutatingControl(view) {
    return !view.canCreate && !view.canJoin && everyActionKey(view).length === 0
        && view.spaces.every(row => row.sourceAction === null)
        && (!view.selected || view.selected.invalid || (!view.selected.canInvite && view.selected.sourceAction === null));
}

async function scenarioA() {
    const h = createHarness();
    h.setStatusResponse({
        status: 'ok', enabled: true, healthy: true, display_name: 'peer-a', public_url: 'https://a.test', fingerprint: 'hm1:' + 'a'.repeat(64),
        pairings: [
            { pair_id: 'pair_issued', role: 'source', state: 'issued', space_id: 'demo', updated_at_ms: 1000, granted_scopes: ['read'] },
            { pair_id: 'pair_active', role: 'target', state: 'active', space_id: 'other', updated_at_ms: 2000, granted_scopes: ['read'] },
            { pair_id: 'pair_blocked', role: 'source', state: 'blocked_recovery', space_id: 'demo', updated_at_ms: 3000, next_action: 'evict', granted_scopes: ['read'] },
        ],
    });
    h.renderOverview();
    await flushTasks();
    const view = h.view();
    same(actionKeys(attentionRow(view, 'pair_issued')), ['cancel'], 'issued source row must offer cancel only (never approve)');
    assert.equal(attentionRow(view, 'pair_active'), null, 'a settled active pairing needs no attention');
    same(actionKeys(attentionRow(view, 'pair_blocked')), ['evict'], 'blocked_recovery with next_action=evict must offer evict and not also resume');
    // #1875 reduction: one actionable list; every pairing is summarised once per space.
    same(view.attention.map(row => row.pairId), ['pair_blocked', 'pair_issued'], 'attention lists only actionable pairings, newest first');
    same(view.spaces.map(row => row.spaceId), ['demo', 'other'], 'one row per space: readiness ∪ pairings');
    const demo = view.spaces.find(row => row.spaceId === 'demo');
    assert.equal(demo.pairingCount, 2);
    assert.equal(demo.attentionCount, 2);
    assert.equal(demo.latest.stateLabel, 'blocked recovery', 'the space row shows its newest pairing');
    assert.equal(view.spaces.find(row => row.spaceId === 'other').readiness.label, 'Not reported',
        'a space without authoritative readiness is explicit, never ready');
    assert.equal(view.selected, null, '#/mesh selects no space');
    console.log('scenario A (actionsFor via the published workspace, one actionable list): ok');
}

async function scenarioB() {
    const h = createHarness();
    h.setStatusResponse(null);
    h.renderOverview();
    await flushTasks();
    const view = h.view();
    assert.equal(view.phase, 'unavailable', 'must publish an honest unavailable state');
    assert.equal(view.instance, null, 'no instance, list or pairing is fabricated');
    same(view.attention, []);
    same(view.spaces, []);
    // The design pack forbids a control that is "expected to fail when
    // clicked" (§3, T15): Create/Accept must be absent, not just visually
    // disabled, when Mesh is unavailable — Refresh (GET-only) may remain.
    assert.equal(view.canCreate, false, 'Create invitation must be absent when Mesh is unavailable');
    assert.equal(view.canJoin, false, 'Accept invitation must be absent when Mesh is unavailable');
    console.log('scenario B (mesh unavailable): ok');
}

async function scenarioJ() {
    // A direct #/mesh/<space-id> deep link (bookmark, typed URL) can reach
    // the detail route even though the nav item and #/mesh overview both
    // correctly hide themselves when Mesh is unavailable — the detail route
    // must independently apply the same absent-not-failing rule.
    const h = createHarness();
    h.setStatusResponse(null);
    h.renderDetail('demo');
    await flushTasks();
    const view = h.view();
    assert.equal(view.phase, 'unavailable', 'detail route must publish an honest unavailable state');
    assert.ok(noMutatingControl(view), 'no Create, Accept or pairing action may be offered when Mesh is unavailable');
    assert.equal(view.selected.members.phase, 'loading', 'members are never read or fabricated without a status');
    console.log('scenario J (detail-route deep link when Mesh is unavailable: no failing controls): ok');
}

async function scenarioC() {
    const h = createHarness();
    h.setIdentity({ client_name: 'mgr-1', permissions: ['read', 'write', 'manage'] });
    h.renderOverview();
    await flushTasks();
    assert.equal(h.meshStatusCallCount(), 0, 'non-admin must never probe meshAdminStatus()');
    assert.equal(h.view().phase, 'unauthorized', 'Requires deployment operator authority');
    h.renderDetail('demo');
    await flushTasks();
    assert.equal(h.meshStatusCallCount(), 0, 'the detail route applies the same render-time gate');
    assert.equal(h.view().phase, 'unauthorized');
    console.log('scenario C (non-admin gate, no network call): ok');
}

async function scenarioD() {
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-create-invitation', {});
    await flushTasks();
    const createDialog = h.dialog();
    assert.equal(createDialog.label, 'Create invitation');
    const createResult = await createDialog.confirm({ spaceId: 'demo' }); // operator selects a space in the picker
    assert.equal(createResult, false, 'create-invitation confirm must not auto-close (secret step owns the dialog)');
    await flushTasks();
    const secretDialog = h.dialog();
    assert.equal(secretDialog.label, 'Invitation created — save the code now');
    const codeEl = h.bindSecretNode();
    assert.ok(codeEl.textContent.length > 0, 'invitation code must be rendered once');
    const savedCode = codeEl.textContent;
    assert.ok(!JSON.stringify(h.published).includes(savedCode), 'the code never enters a published view');
    assert.ok(!JSON.stringify(h.published).includes('SECRET-VALUE-XYZ'), 'the secret never enters a published view');

    // Dismiss via a close control WITHOUT acknowledging: the secret must
    // still be destroyed (mirrors the Access view's one-time-secret contract).
    const refreshesBeforeDismissal = h.refreshCallCount();
    h.closeViaControl();
    assert.equal(codeEl.textContent, '', 'dismissal must zero the rendered code');
    assert.equal(h.dialog(), null, 'dismissal closes the secret dialog');
    assert.equal(h.refreshCallCount() - refreshesBeforeDismissal, 1, 'dismissal lists the durable issued invitation');
    secretDialog.copy();
    same(h.toasts.at(-1), { kind: 'warn', text: 'Code already cleared — create a new invitation' },
        'copy after teardown has nothing left to copy');
    secretDialog.bindCode(codeEl);
    assert.equal(codeEl.textContent, '', 'a late re-mount cannot resurrect the cleared code');
    assert.ok(savedCode.length > 10);
    console.log('scenario D (invitation code display + teardown on dismissal): ok');
}

async function scenarioE() {
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-create-invitation', {});
    await flushTasks();
    await h.dialog().confirm({ spaceId: 'demo' });
    await flushTasks();
    const lockedRoute = h.location.hash;
    h.location.hash = '#/dashboard';
    h.flushHashQueue();
    assert.equal(h.location.hash, lockedRoute, 'navigating away while the invitation code is displayed must be reverted');
    // A same-session re-render of the workspace keeps the displayed code.
    const node = h.bindSecretNode();
    h.renderOverview();
    await flushTasks();
    assert.equal(h.dialog().kind, 'secret', 'a refresh keeps the locked secret dialog');
    assert.ok(node.textContent.length > 0, 'a refresh does not clear a code the operator has not saved');
    console.log('scenario E (nav lock reverts off-route navigation; refresh keeps the code): ok');
}

async function scenarioF() {
    const h = createHarness();
    h.setStatusResponse({
        status: 'ok', enabled: true, healthy: true,
        pairings: [{ pair_id: 'pair_evict_me', role: 'source', state: 'approved', space_id: 'demo', updated_at_ms: 1, granted_scopes: ['read'] }],
    });
    h.renderOverview();
    await flushTasks();
    h.act('mesh-run-action', { pairId: 'pair_evict_me', meshAction: 'evict' });
    const dialog = h.dialog();
    assert.equal(dialog.verb, 'Evict');
    assert.equal(dialog.destructive, true);
    assert.equal(dialog.typed, 'demo', 'destructive evict must require the space_id as the typed challenge');
    assert.equal(dialog.reason, true, 'evict records an audit reason');
    assert.equal(await dialog.confirm({ typed: 'wrong-space' }), false, 'a mismatched typed id is refused at click time');
    assert.equal(h.dialog().error, 'Type the exact space id to confirm.');
    assert.equal(h.meshActionCalls.length, 0, 'a mismatched typed id causes zero POST');
    assert.equal(await h.dialog().confirm({ typed: 'demo', reason: '  peer retired  ' }), true);
    same(h.meshActionCalls, [{ action: 'evict', args: { pair_id: 'pair_evict_me', operator: 'admin-1', reason: 'peer retired' } }]);
    assert.equal(h.dialog(), null, 'success closes the dialog');
    same(h.toasts, [{ kind: 'ok', text: 'Evict succeeded' }]);
    assert.equal(h.refreshCallCount(), 1);
    console.log('scenario F (destructive action typed confirmation): ok');
}

async function scenarioG() {
    const h = createHarness();
    h.setStatusResponse({
        status: 'ok', enabled: true, healthy: true,
        pairings: [{ pair_id: 'pair_resume_me', role: 'source', state: 'awaiting_acks', space_id: 'demo', updated_at_ms: 1, granted_scopes: ['read'] }],
    });
    h.renderOverview();
    await flushTasks();
    h.setMeshActionAutoResolve(false);
    h.act('mesh-run-action', { pairId: 'pair_resume_me', meshAction: 'resume' });
    const dialog = h.dialog();
    const confirmPromise = dialog.confirm({});
    assert.equal(h.dialog().busy, true, 'the dialog shows its request in flight');
    assert.equal(await dialog.confirm({}), false, 'a duplicate confirm is refused while in flight');
    assert.equal(h.meshActionCalls.length, 1);
    h.bumpEpoch(); // simulate navigation away while the request is in flight
    h.settleLastAction({ status: 'ok', pair_id: 'pair_resume_me', state: 'active' });
    const outcome = await confirmPromise;
    assert.equal(outcome, false, 'a stale continuation must not report success to the dialog');
    same(h.toasts, [], 'a stale continuation must not toast');
    assert.equal(h.refreshCallCount(), 0, 'a stale continuation must not refresh');
    console.log('scenario G (stale continuation drops its effect): ok');
}

async function scenarioH() {
    // #/mesh/<space-id> selects the space in the same workspace: real numeric
    // fields end to end are published as text, never thrown on.
    const h = createHarness();
    h.setStatusResponse({
        status: 'ok', enabled: true, healthy: true, display_name: 'peer-a', public_url: 'https://a.test', fingerprint: 'hm1:' + 'a'.repeat(64),
        pairings: [{ pair_id: 'pair_active', role: 'source', state: 'active', space_id: 'demo', updated_at_ms: 1000, granted_scopes: ['read'], base_epoch: 0 }],
    });
    h.setMembersResponse({
        status: 'ok', space_id: 'demo', membership_epoch: 4,
        members: [{ node_id: 'node0', display_name: '', endpoint: '', fingerprint: '', scopes: null }],
    });
    h.renderDetail('demo');
    assert.equal(h.view().selected.members.phase, 'loading', 'members are loading until their read settles');
    await flushTasks();
    const selected = h.view().selected;
    assert.equal(selected.members.membershipEpoch, '4', 'membership epoch must render (not throw)');
    assert.equal(selected.members.rows.length, 1, 'active member count must render');
    same(selected.members.rows[0], { displayName: '', fingerprint: '', endpoint: '', scopes: [], evictPairId: '' });
    // An 'active' source session offers no operator action (nothing to do);
    // its diagnostics are the proof this space's pairing session is listed.
    const row = selectedPairing(h.view(), 'pair_active');
    same(actionKeys(row), []);
    assert.equal(row.diagnostics.find(item => item.label === 'Pair ID').value, 'pair_active', "this space's pairing sessions must render");
    assert.equal(row.diagnostics.find(item => item.label === 'Base epoch').value, '0', 'a zero diagnostic is a value, not absent');
    assert.equal(h.view().attention.length, 0, 'the overview content stays in the same workspace');
    console.log('scenario H (selected space with real numeric fields, no throw): ok');
}

async function scenarioI() {
    // A truncated members response (§5.0: ResponseLimitMiddleware wraps every
    // route including /api/admin/mesh/*, admin-api.js's _meshFetch surfaces it
    // as {status:'truncated', message}) must render as an honest error state,
    // never a fabricated "no active members" empty state — loadMembers() must
    // positive-match status:'ok', not merely reject status:'error'.
    const h = createHarness();
    h.setStatusResponse({
        status: 'ok', enabled: true, healthy: true,
        pairings: [{ pair_id: 'pair_active', role: 'source', state: 'active', space_id: 'demo', updated_at_ms: 1000, granted_scopes: ['read'] }],
    });
    h.setMembersResponse({ status: 'truncated', message: "Response exceeded the console's 512 KB limit — use an MCP client for this operation." });
    h.renderDetail('demo');
    await flushTasks();
    const members = h.view().selected.members;
    assert.equal(members.phase, 'error', 'a truncated response must never render as a fabricated empty state');
    assert.equal(members.rows, undefined);
    assert.ok(members.error.includes('512 KB'), 'the truncation message must surface honestly');
    console.log('scenario I (truncated members response renders honest error, not fabricated empty state): ok');
}

async function scenarioK() {
    // mesh_admin.py's process-lock check is unconditional and precedes even
    // GET /status, so healthy:false can only appear in a genuinely successful
    // (200, status:'ok') response via a narrow lock-loss race between that
    // entry check and _status()'s own read of it. It must be treated exactly
    // like an unreachable Mesh: no mutating control anywhere, and the members
    // read (which could expose a per-member force-evict) is never sent.
    const h = createHarness();
    const unhealthyStatus = statusWithSources([sourceEntry('demo', 'ready'), sourceEntry('prep', 'local_only_can_prepare')], {
        healthy: false, display_name: 'peer-a',
        pairings: [
            { pair_id: 'pair_issued', role: 'source', state: 'issued', space_id: 'demo', updated_at_ms: 1000, granted_scopes: ['read'], target_fingerprint: 'hm1:' + 'b'.repeat(64) },
            { pair_id: 'pair_owner', role: 'source', state: 'active', space_id: 'demo', updated_at_ms: 900, granted_scopes: ['read'], target_fingerprint: 'hm1:' + 'b'.repeat(64) },
        ],
    });

    h.setStatusResponse(unhealthyStatus);
    h.renderOverview();
    await flushTasks();
    assert.equal(h.view().instance.healthy, false);
    assert.ok(noMutatingControl(h.view()), 'overview: no Create, Accept, Prepare or pairing action when unhealthy');

    let membersCalls = 0;
    h.setMembersResponse({
        get status() { membersCalls += 1; return 'ok'; }, space_id: 'demo', membership_epoch: 2,
        members: [{ node_id: 'b'.repeat(64), display_name: '', endpoint: 'https://b.test', fingerprint: 'hm1:' + 'b'.repeat(64), scopes: ['read'] }],
    });
    h.renderDetail('demo');
    await flushTasks();
    const view = h.view();
    assert.ok(noMutatingControl(view), 'detail: no Create, Prepare or pairing action when unhealthy');
    assert.equal(view.selected.members.phase, 'unavailable', 'detail: members are not read while Mesh is unhealthy');
    assert.equal(membersCalls, 0, 'detail: Members-panel Evict cannot appear, even for a matched owner session');
    console.log('scenario K (unhealthy-but-reachable Mesh status: no failing controls anywhere, including Members-panel Evict): ok');
}

async function scenarioL() {
    // Click-time re-check (defense in depth). A route render disposes the
    // mount and closes the dialog, so the stale confirm is inert; behind a
    // still-open dialog (no mount disposal) the confirm re-checks
    // availability itself and refuses instead of firing a mutation the
    // process-lock middleware is guaranteed to 503.
    for (const keepMount of [false, true]) {
        const h = createHarness();
        h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
        h.renderOverview();
        await flushTasks();
        h.act('mesh-create-invitation', {});
        const dialog = h.dialog();
        h.setStatusResponse({ status: 'ok', enabled: true, healthy: false, pairings: [] });
        h.renderOverview({ keepMount }); // simulates the background Refresh
        await flushTasks();
        assert.equal(h.dialog() === null, !keepMount, 'a disposed mount closes its dialog');
        const result = await dialog.confirm({ spaceId: 'demo' });
        assert.equal(result, false, 'a stale-availability confirm must not report success');
        assert.equal(h.meshActionCalls.length, 0, 'no Mesh mutation may fire once availability was lost while the dialog was open');
        if (keepMount) assert.match(h.dialog().error, /Mesh became unavailable/);
    }
    console.log('scenario L (click-time availability re-check blocks a stale-dialog invitation mutation): ok');
}

async function scenarioM() {
    // Same class of bug, for the generic pairing-action confirm (evict/
    // resume/cancel/etc via confirmMeshAction) rather than the invitation
    // create/accept flows.
    for (const keepMount of [false, true]) {
        const h = createHarness();
        h.setStatusResponse({
            status: 'ok', enabled: true, healthy: true,
            pairings: [{ pair_id: 'pair_resume_me', role: 'source', state: 'awaiting_acks', space_id: 'demo', updated_at_ms: 1, granted_scopes: ['read'] }],
        });
        h.renderOverview();
        await flushTasks();
        h.act('mesh-run-action', { pairId: 'pair_resume_me', meshAction: 'resume' });
        const dialog = h.dialog();
        assert.equal(dialog.verb, 'Resume');

        h.setStatusResponse({
            status: 'ok', enabled: true, healthy: false,
            pairings: [{ pair_id: 'pair_resume_me', role: 'source', state: 'awaiting_acks', space_id: 'demo', updated_at_ms: 1, granted_scopes: ['read'] }],
        });
        h.renderOverview({ keepMount });
        await flushTasks();

        const result = await dialog.confirm({});
        assert.equal(result, false, 'a stale-availability confirm must not report success');
        assert.equal(h.meshActionCalls.length, 0, 'no Mesh mutation may fire once availability was lost while the dialog was open');
        if (keepMount) assert.match(h.dialog().error, /Mesh became unavailable/);
    }
    console.log('scenario M (click-time availability re-check blocks a stale-dialog pairing-action mutation): ok');
}

async function scenarioN() {
    // state.status survives an ordinary route change — only loadStatus()
    // overwrites it, asynchronously. While a post-navigation reload is still
    // in flight, state.status is a stale answer to a question about a route
    // that no longer exists. meshAvailableNow() must fail closed on
    // "unknown/pending", never fall back to an earlier healthy reading.
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-create-invitation', {});
    const dialog = h.dialog();

    h.setStatusAutoResolve(false); // the next status reload will hang, unresolved
    h.bumpEpoch();
    h.renderOverview({ keepMount: true }); // starts loadStatus() for the new epoch, pending
    const refreshing = h.view();
    assert.equal(refreshing.refreshing, true, 'the previous status is shown as refreshing');
    assert.ok(noMutatingControl(refreshing), 'no control is offered from a status of another route');

    const result = await dialog.confirm({ spaceId: 'demo' });
    assert.equal(result, false, 'a confirm during a pending, not-yet-resolved status reload must not report success');
    assert.equal(h.meshActionCalls.length, 0, 'no Mesh mutation may fire while availability is unknown (reload pending)');
    console.log('scenario N (click-time guard fails closed while a post-navigation status reload is still pending): ok');
}

async function scenarioO() {
    // The workspace and Create picker consume only authoritative readiness.
    // Ready entries may create, exact local/preparing entries may
    // prepare/resume, and unsafe entries expose their reason without an action.
    const h = createHarness();
    const entries = [
        sourceEntry('demo', 'local_only_can_prepare'),
        sourceEntry('ready-one', 'ready'),
        sourceEntry('resume-me', 'preparing'),
        sourceEntry('blocked-resume', 'preparing', { resumable: false }),
        sourceEntry('broken', 'unsafe', {
            source_initializable: false, can_create_invitation: false,
            message: 'Manual recovery is required.',
        }),
        sourceEntry('temporarily-offline', 'unavailable', {
            message: 'This source could not be inspected; retry when its storage is available.',
        }),
    ];
    h.setStatusResponse(statusWithSources(entries));
    h.renderOverview();
    await flushTasks();
    const rows = new Map(h.view().spaces.map(row => [row.spaceId, row]));
    assert.equal(rows.get('demo').sourceAction, 'Prepare for Project Mesh', 'initializable source must offer Prepare');
    assert.equal(rows.get('resume-me').sourceAction, 'Resume preparation', 'exact preparing source must offer the honest Resume label');
    assert.equal(rows.get('blocked-resume'), undefined, 'incoherent non-resumable preparing readiness is omitted');
    same(rows.get('ready-one').readiness, { known: true, label: 'ready', tone: 'success', message: 'Ready to create an invitation.' });
    assert.equal(rows.get('ready-one').sourceAction, null, 'ready sources are created through the single Create flow');
    assert.equal(rows.get('broken').sourceAction, null, 'unsafe source must expose no repair action');
    assert.equal(rows.get('broken').readiness.message, 'Manual recovery is required.', 'unsafe refusal reason must remain visible');
    assert.equal(rows.get('broken').readiness.tone, 'danger');
    assert.equal(rows.get('temporarily-offline').readiness.label, 'unavailable', 'unavailable source state must be visible');
    assert.equal(rows.get('temporarily-offline').sourceAction, null, 'unavailable source must expose no action');

    h.act('mesh-create-invitation', {});
    const picker = h.dialog();
    assert.equal(picker.label, 'Create invitation');
    same(picker.sources, ['ready-one'], 'only the eligible ready source is selectable');
    assert.equal(picker.selected, 'ready-one');
    assert.equal(h.toolCalls.length, 0, 'Create/source picker must never call space_list');
    h.closeViaControl();
    h.act('mesh-create-invitation', { spaceId: 'ready-one' });
    assert.equal(h.dialog().selected, 'ready-one', 'a space-specific Create preselects that source');
    h.closeViaControl();
    h.act('mesh-create-invitation', { spaceId: 'demo' });
    assert.equal(h.dialog().selected, 'ready-one', 'a non-ready prefill is never preselected');
    console.log('scenario O (authoritative readiness: prepare/ready/resume/unsafe in the workspace, ready-only picker): ok');
}

async function scenarioP() {
    // Neutral, purpose-specific confirmation: exact id + quiescence, one POST,
    // no invitation chaining, and a refresh only after success.
    const h = createHarness();
    const entry = sourceEntry('demo', 'local_only_can_prepare');
    h.setStatusResponse(statusWithSources([entry]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-prepare-source', { spaceId: 'demo' });
    const dialog = h.dialog();
    assert.equal(dialog.kind, 'prepare');
    assert.equal(dialog.label, 'Prepare for Project Mesh');
    assert.equal(dialog.destructive, undefined, 'preparation must use the neutral dialog, not destructive red');
    assert.equal(dialog.spaceId, 'demo');

    assert.equal(await dialog.confirm({ typed: 'demo', quiesced: false }), false, 'typed id alone is insufficient');
    assert.equal(h.dialog().error, 'Confirm that all same-space writers are quiesced.');
    assert.equal(await dialog.confirm({ typed: 'dem', quiesced: true }), false, 'quiescence with a wrong id is insufficient');
    assert.equal(h.dialog().error, 'Type the exact space id to confirm.');
    assert.equal(h.meshActionCalls.length, 0);

    h.setMeshActionAutoResolve(false);
    const first = dialog.confirm({ typed: 'demo', quiesced: true });
    const duplicate = await dialog.confirm({ typed: 'demo', quiesced: true });
    assert.equal(duplicate, false, 'duplicate submit must be refused while preparation is in flight');
    assert.equal(h.meshActionCalls.length, 1, 'double submit must produce one request');
    assert.equal(h.meshActionCalls[0].action, 'prepare-source');
    assert.equal(h.meshActionCalls[0].args.space_id, 'demo');
    assert.equal(h.meshActionCalls[0].args.quiesced, true);
    assert.equal(h.meshActionCalls[0].args.expected_state_token, entry.state_token);
    same(Object.keys(h.meshActionCalls[0].args).sort(),
        ['expected_state_token', 'quiesced', 'space_id']);
    assert.ok(!h.meshActionCalls.some(call => call.action === 'invitation'), 'preparation must never auto-create an invitation');
    h.settleLastAction({ status: 'ok', result: 'prepared', source: sourceEntry('demo', 'ready') });
    assert.equal(await first, true);
    assert.equal(h.dialog(), null, 'success closes the dialog');
    assert.equal(h.refreshCallCount(), 1, 'successful preparation refreshes authoritative readiness once');
    assert.ok(h.toasts.some(t => t.text.includes('prepared for Project Mesh')));
    assert.ok(!h.meshActionCalls.some(call => call.action === 'invitation'), 'success still must not chain into invitation creation');
    console.log('scenario P (neutral prepare confirmation, exact payload, no auto-invite, refresh): ok');
}

async function scenarioQ() {
    // Route, dialog, and session staleness are checked before fetch. The server
    // state token is not a substitute for those browser ownership guards.
    for (const staleKind of ['route', 'modal', 'session']) {
        const h = createHarness();
        h.setStatusResponse(statusWithSources([sourceEntry('demo', 'local_only_can_prepare')]));
        h.renderOverview();
        await flushTasks();
        h.act('mesh-prepare-source', { spaceId: 'demo' });
        const staleDialog = h.dialog();

        if (staleKind === 'route') {
            h.bumpEpoch();
        } else if (staleKind === 'modal') {
            h.act('mesh-create-invitation', {}); // replaces the preparation dialog
        } else {
            h.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
            h.setSessionGeneration(2);
            h.renderOverview();
            await flushTasks();
        }

        assert.equal(await staleDialog.confirm({ typed: 'demo', quiesced: true }), false, `${staleKind} dialog must refuse`);
        assert.equal(h.meshActionCalls.length, 0, `${staleKind} dialog must cause zero POST`);
        assert.equal(h.refreshCallCount(), 0, `${staleKind} refusal must not refresh`);
    }
    console.log('scenario Q (route/dialog/session stale preparation causes zero POST): ok');
}

async function scenarioR() {
    // Backend optimistic-concurrency refusal is displayed once, never retried
    // and never followed by invitation or automatic refresh.
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('resume-me', 'preparing')]));
    h.setMeshActionResponse('prepare-source', {
        status: 'error', code: 'source_state_changed', message: 'Source state changed.',
    });
    h.renderOverview();
    await flushTasks();
    h.act('mesh-prepare-source', { spaceId: 'resume-me' });
    const dialog = h.dialog();
    assert.equal(dialog.label, 'Resume preparation');
    assert.equal(await dialog.confirm({ typed: 'resume-me', quiesced: true }), false);
    assert.equal(h.meshActionCalls.length, 1, 'stale-token refusal must not auto-retry');
    assert.equal(h.meshActionCalls[0].action, 'prepare-source');
    assert.equal(h.refreshCallCount(), 0, 'stale-token refusal requires an explicit operator refresh');
    assert.ok(h.dialog().error.includes('not retried automatically'));
    assert.equal(h.dialog().busy, false, 'the refused dialog can be corrected or closed');
    assert.ok(!h.meshActionCalls.some(call => call.action === 'invitation'));
    console.log('scenario R (resume + backend stale refusal: no retry/refresh/invite): ok');
}

async function scenarioS() {
    // Malformed, missing, duplicate, or semantically incoherent readiness is
    // omitted fail-closed.  eligible_spaces is the documented list[str]
    // projection; legacy/object-shaped lookalikes are not accepted.
    const missingToken = sourceEntry('missing-token', 'local_only_can_prepare');
    delete missingToken.state_token;
    const invalidEntries = [
        sourceEntry('bad-token', 'local_only_can_prepare', { state_token: 'not-a-token' }),
        missingToken,
        sourceEntry('false-ready', 'ready', { source_ready: false }),
        sourceEntry('false-local', 'local_only_can_prepare', { source_initializable: false }),
        sourceEntry('wrong-reason', 'local_only_can_prepare', { reason_code: 'ready' }),
        sourceEntry('duplicate', 'local_only_can_prepare'),
        sourceEntry('duplicate', 'local_only_can_prepare', { state_token: 'd'.repeat(64) }),
    ];
    const h = createHarness();
    h.setStatusResponse(statusWithSources(invalidEntries, {
        eligible_spaces: ['false-ready'],
    }));
    h.renderOverview();
    await flushTasks();
    const published = JSON.stringify(h.view());
    for (const spaceId of invalidEntries.map(entry => entry.space_id)) {
        assert.ok(!published.includes(spaceId), `${spaceId} malformed readiness must be omitted entirely`);
    }
    h.act('mesh-create-invitation', {});
    same(h.dialog().sources, [], 'malformed readiness must yield no selectable source');
    assert.equal(h.dialog().confirm, null, 'malformed readiness must yield no mutation callback');

    const objectProjection = createHarness();
    const ready = sourceEntry('ready-one', 'ready');
    objectProjection.setStatusResponse(statusWithSources([ready], {
        eligible_spaces: [{ space_id: 'ready-one' }],
    }));
    objectProjection.renderOverview();
    await flushTasks();
    objectProjection.act('mesh-create-invitation', {});
    same(objectProjection.dialog().sources, [], 'eligible_spaces objects must not be treated as string ids');
    assert.equal(objectProjection.dialog().confirm, null);
    console.log('scenario S (malformed/incoherent readiness and non-string eligibility fail closed): ok');
}

async function scenarioT() {
    // Invitation issuance is one-shot: the navigation/close lock starts before
    // the POST, blocks duplicate submit and dismissal, and is transferred to
    // the secret display.  Refusal and stale-session paths release it.
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-create-invitation', {});
    h.setMeshActionAutoResolve(false);
    const create = h.dialog();
    const pending = create.confirm({ spaceId: 'demo' });
    assert.equal(h.meshActionCalls.length, 1);
    same(h.meshActionCalls[0], { action: 'invitation', args: { space_id: 'demo', scopes: ['read'] } });
    assert.equal(h.closeControlsEnabled(), false, 'dismiss controls must be disabled before the invitation POST settles');
    assert.equal(await create.confirm({ spaceId: 'demo' }), false, 'direct duplicate submit must be refused');
    assert.equal(h.meshActionCalls.length, 1, 'duplicate confirm must not issue a second one-shot POST');
    assert.equal(h.closeViaControl(), false, 'the pending invitation dialog cannot be explicitly dismissed');
    const lockedHash = h.location.hash;
    h.location.hash = '#/dashboard';
    h.flushHashQueue();
    assert.equal(h.location.hash, lockedHash, 'navigation is locked while the one-shot response is pending');
    h.renderOverview(); // a refresh keeps the in-flight dialog and its lock
    await flushTasks();
    assert.equal(h.dialog().kind, 'create', 'a same-session refresh keeps the pending one-shot dialog');
    h.settleLastAction({
        status: 'ok', pair_id: 'pair_new', secret: 'SECRET-VALUE-XYZ',
        invitation: 'SIGNED_INVITATION_B64', source_endpoint: 'https://a.test',
        source_fingerprint: 'hm1:' + 'a'.repeat(64),
    });
    assert.equal(await pending, false);
    assert.equal(h.dialog().label, 'Invitation created — save the code now');
    assert.equal(h.closeControlsEnabled(), true, 'the secret step restores its own dismissal controls');
    h.location.hash = '#/spaces';
    h.flushHashQueue();
    assert.equal(h.location.hash, lockedHash, 'the same lock remains active while the secret is displayed');
    assert.equal(h.closeViaControl(), true);
    h.location.hash = '#/dashboard';
    h.flushHashQueue();
    assert.equal(h.location.hash, '#/dashboard', 'dismissing the secret releases the transferred lock');

    const refused = createHarness();
    refused.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    refused.renderOverview();
    await flushTasks();
    refused.act('mesh-create-invitation', {});
    refused.setMeshActionAutoResolve(false);
    const refusedPending = refused.dialog().confirm({ spaceId: 'demo', commit: true });
    same(refused.meshActionCalls[0].args.scopes, ['read', 'commit'], 'commit scope is requested only when ticked');
    refused.settleLastAction({ status: 'error', message: 'Invitation refused.' });
    assert.equal(await refusedPending, false);
    assert.equal(refused.closeControlsEnabled(), true, 'refusal re-enables dismissal');
    assert.match(refused.dialog().error, /refused/);
    refused.location.hash = '#/dashboard';
    refused.flushHashQueue();
    assert.equal(refused.location.hash, '#/dashboard', 'refusal releases navigation');

    const stale = createHarness();
    stale.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    stale.renderOverview();
    await flushTasks();
    stale.act('mesh-create-invitation', {});
    stale.setMeshActionAutoResolve(false);
    const stalePending = stale.dialog().confirm({ spaceId: 'demo' });
    stale.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
    stale.settleLastAction({
        status: 'ok', secret: 'LATE-SECRET', invitation: 'LATE-INVITATION',
        source_endpoint: 'https://late.test', source_fingerprint: 'hm1:' + 'b'.repeat(64),
    });
    assert.equal(await stalePending, false);
    assert.equal(stale.dialog().kind, 'create', 'late cross-session response must never display the secret');
    assert.ok(!JSON.stringify(stale.published).includes('LATE-SECRET'));
    same(stale.toasts, []);
    assert.equal(stale.refreshCallCount(), 0);
    stale.location.hash = '#/dashboard';
    stale.flushHashQueue();
    assert.equal(stale.location.hash, '#/dashboard', 'stale-session discard releases navigation without DOM effects');

    const superseded = createHarness();
    superseded.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    superseded.renderOverview();
    await flushTasks();
    superseded.act('mesh-create-invitation', {});
    superseded.setMeshActionAutoResolve(false);
    const abandoned = superseded.dialog().confirm({ spaceId: 'demo' });
    superseded.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
    superseded.setSessionGeneration(2);
    assert.equal(superseded.dialog(), null, 'a session change closes the pending dialog');
    superseded.renderOverview();
    await flushTasks();
    superseded.act('mesh-create-invitation', {});
    superseded.setMeshActionAutoResolve(true);
    assert.equal(await superseded.dialog().confirm({ spaceId: 'demo' }), false);
    assert.equal(superseded.dialog().label, 'Invitation created — save the code now', 'an abandoned old-session request must not poison a new login');
    const newSessionCode = superseded.bindSecretNode();
    const codeText = newSessionCode.textContent;
    superseded.settleLastAction({
        status: 'ok', secret: 'OLD-LATE-SECRET', invitation: 'OLD-LATE-INVITATION',
        source_endpoint: 'https://old.test', source_fingerprint: 'hm1:' + 'c'.repeat(64),
    });
    assert.equal(await abandoned, false);
    assert.equal(newSessionCode.textContent, codeText, 'the old response must not replace the new session secret');
    assert.ok(!JSON.stringify(superseded.published).includes('OLD-LATE-SECRET'));

    // A session change while a code is displayed zeroes it immediately.
    superseded.setSessionGeneration(3);
    assert.equal(newSessionCode.textContent, '', 'a session change clears a displayed code');
    assert.equal(superseded.dialog(), null);
    console.log('scenario T (one-shot invitation pre-POST lock, transfer, release, stale fail-close): ok');
}

// ───────────── #604 Join a Mesh space: preview, create-on-accept, watch ─────────────

const JOIN_PAIR = 'pair_' + 'c'.repeat(32);
const JOIN_SPACE = 'meshspace';
const JOIN_SOURCE_FP = 'hm1:' + 'b'.repeat(64);

function joinCode(extra = {}) {
    return Buffer.from(JSON.stringify({
        v: 1, secret: 'one-time-secret', source_endpoint: 'https://source.test',
        invitation: 'signed-invitation', ...extra,
    })).toString('base64url');
}

function joinPreview(reason = 'create_blank_space', overrides = {}) {
    return {
        status: 'ok',
        preview: {
            pair_id: JOIN_PAIR, space_id: JOIN_SPACE, source_fingerprint: JOIN_SOURCE_FP,
            source_endpoint: 'https://source.test', membership_epoch: 1,
            issued_at_ms: 1_800_000_000_000, expires_at_ms: 1_800_003_600_000,
        },
        target: {
            space_id: JOIN_SPACE, exists: reason !== 'create_blank_space',
            blank: reason !== 'populated_target', reserved: reason === 'space_reserved',
            pairing_state: reason === 'pairing_exists' ? 'claimed' : null, reason_code: reason,
            can_accept_existing: reason === 'use_existing_blank_space',
            can_create_and_accept: reason === 'create_blank_space',
            can_retry_accept: reason === 'retry_claimed_accept',
            requested_scopes: reason === 'retry_claimed_accept' ? ['commit', 'read'] : null,
            ...overrides,
        },
    };
}

const PENDING = { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed', approval: 'pending' };
const APPROVED = { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed', approval: 'approved' };

function joinHarness({ preview = joinPreview(), approval = PENDING, accept, enroll } = {}) {
    const h = createHarness();
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.setPreviewResponse(preview);
    h.setApprovalResponse(approval);
    h.setMeshActionResponse('accept', accept || { status: 'ok', pair_id: JOIN_PAIR, space_id: JOIN_SPACE, state: 'claimed' });
    h.setMeshActionResponse('enroll', enroll || { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 });
    return h;
}

async function openJoin(h, returnToSpaceId = '') {
    h.renderOverview();
    await flushTasks();
    h.act('mesh-accept-invitation', returnToSpaceId ? { spaceId: returnToSpaceId } : {});
    h.flushHashQueue();
    h.renderJoinPage(returnToSpaceId);
    await flushTasks();
    return {
        title: 'Join a shared space',
        onConfirm: () => h.el('meshAccSubmit').dispatch('click'),
    };
}

async function pasteCode(h, code = joinCode()) {
    h.el('meshAccCode').value = code;
    h.el('meshAccCode').dispatch('input');
    await flushTasks();
}

function attest(h) {
    h.el('meshAccQuiesced').checked = true;
    h.el('meshAccQuiesced').dispatch('change');
}

async function joinToWatch(h) {
    const modal = await openJoin(h);
    await pasteCode(h);
    attest(h);
    assert.equal(await modal.onConfirm(), false);
    assert.ok(h.el('meshJoinWait'), 'accept must hand the page to the approval watch');
}

const enrollCalls = h => h.meshActionCalls.filter(c => c.action === 'enroll');

async function scenarioU() {
    // Happy path: server preview drives the summary/target, one confirmed
    // action creates the signed space then accepts, the watch observes
    // approval on its 30 s cadence (plus Check now) and enrolls exactly once.
    const h = joinHarness();
    const modal = await openJoin(h);
    assert.equal(modal.title, 'Join a shared space');
    assert.equal(h.el('meshAccSubmit').disabled, true, 'nothing to accept before a server preview');
    assert.equal(await modal.onConfirm(), false);
    assert.equal(h.meshActionCalls.length + h.toolCalls.length, 0, 'no POST without a reviewed invitation');

    await pasteCode(h);
    assert.equal(h.previewCalls.length, 1);
    assert.deepEqual(
        [h.previewCalls[0].invitation, h.previewCalls[0].sourceEndpoint, h.previewCalls[0].extra],
        ['signed-invitation', 'https://source.test', 0],
        'preview sends only the invitation and endpoint — never the secret',
    );
    const summary = h.el('meshJoinSummary').innerHTML;
    assert.ok(summary.includes(JOIN_SOURCE_FP) && summary.includes(JOIN_SPACE) && summary.includes('will be created'));
    assert.equal(h.location.hash, '#/mesh/join/invitation', 'the invitation code is not placed in the route');
    assert.equal(h.el('meshAccSubmit').textContent, 'Create space & accept');
    assert.equal(h.el('meshAccSubmit').disabled, true, 'quiescence attestation is still required');
    attest(h);
    assert.equal(h.el('meshAccSubmit').disabled, false);

    assert.equal(await modal.onConfirm(), false, 'the watch owns the page after accept');
    assert.deepEqual(h.toolCalls.map(c => c.tool), ['space_create']);
    assert.equal(h.toolCalls[0].args.space_id, JOIN_SPACE, 'the created target is the signed invitation space');
    const accepts = h.meshActionCalls.filter(c => c.action === 'accept');
    assert.equal(accepts.length, 1);
    assert.equal(accepts[0].args.target_space_id, JOIN_SPACE);
    assert.equal(accepts[0].args.secret, 'one-time-secret');
    assert.equal(h.refreshCallCount(), 0, 'no route refresh while the watch is open');

    assert.equal(h.approvalCalls.length, 0, 'first automatic check waits one interval');
    await h.advance(30_000);
    assert.equal(h.approvalCalls.length, 1);
    assert.ok(h.el('meshJoinStatus').textContent.startsWith('Not approved yet'));
    await h.advance(30_000);
    assert.equal(h.approvalCalls.length, 2);
    h.el('meshJoinCheckNow').dispatch('click');
    await flushTasks();
    assert.equal(h.approvalCalls.length, 3, 'Check now observes on demand');
    assert.equal(enrollCalls(h).length, 0, 'pending approval never enrolls');

    h.setApprovalResponse(APPROVED);
    await h.advance(30_000);
    assert.equal(h.approvalCalls.length, 4);
    assert.equal(enrollCalls(h).length, 1);
    assert.equal(JSON.stringify(enrollCalls(h)[0].args), JSON.stringify({ pair_id: JOIN_PAIR }));
    assert.equal(h.el('meshJoinImport').textContent, 'Snapshot import: complete');
    assert.equal(h.el('meshJoinAcks').textContent, 'Acknowledgements: complete');
    assert.ok(h.el('meshJoinStatus').textContent.includes('Enrollment complete'));

    h.el('meshJoinCheckNow').dispatch('click');
    await h.advance(20 * 60_000);
    assert.equal(h.approvalCalls.length, 4, 'a finished flow never checks again');
    assert.equal(enrollCalls(h).length, 1, 'enrollment is never repeated');
    assert.equal(h.pendingTimers(), 0);
    console.log('scenario U (Join preview, create-on-accept, bounded watch, single enroll): ok');
}

async function scenarioY() {
    // 15-minute bound: exactly 30 automatic checks, then manual only.
    const h = joinHarness();
    await joinToWatch(h);
    await h.advance(15 * 60_000);
    assert.equal(h.approvalCalls.length, 30);
    await h.advance(45 * 60_000);
    assert.equal(h.approvalCalls.length, 30, 'no automatic check after 15 minutes');
    assert.equal(h.pendingTimers(), 0);
    assert.ok(h.el('meshJoinStatus').textContent.includes('Automatic checks stopped after 15 minutes'));
    h.el('meshJoinCheckNow').dispatch('click');
    await flushTasks();
    assert.equal(h.approvalCalls.length, 31, 'manual checks remain available');
    assert.ok(h.el('meshJoinStatus').textContent.includes('use Check now'));
    await h.advance(10 * 60_000);
    assert.equal(h.approvalCalls.length, 31, 'a manual check does not restart automatic checks');
    h.setApprovalResponse(APPROVED);
    h.el('meshJoinCheckNow').dispatch('click');
    await flushTasks();
    assert.equal(enrollCalls(h).length, 1, 'an on-demand observed approval still enrolls once');

    // A manual check in flight when the automatic tick fires keeps the cadence.
    const k = joinHarness();
    await joinToWatch(k);
    const slow = deferred();
    k.setApprovalResponse(() => slow.promise);
    await k.advance(20_000);
    k.el('meshJoinCheckNow').dispatch('click');
    await k.advance(10_000);
    assert.equal(k.approvalCalls.length, 1, 'never two checks in flight');
    slow.resolve(PENDING);
    await flushTasks();
    k.setApprovalResponse(PENDING);
    await k.advance(30_000);
    assert.equal(k.approvalCalls.length, 2, 'automatic checks continue after an overlapping manual check');
    console.log('scenario Y (15-minute bound, manual-only afterwards, no overlap): ok');
}

async function scenarioZ() {
    // Route change, logout, session change and return to Mesh stop every
    // automatic check before its request; a late approval cannot enroll.
    const form = joinHarness();
    await openJoin(form);
    await pasteCode(form);
    const invitationField = form.el('meshAccCode');
    form.navigate('/dashboard');
    assert.equal(invitationField.value, '', 'leaving the form clears its one-time invitation code');

    for (const kind of ['route', 'logout', 'session', 'close']) {
        const h = joinHarness();
        await joinToWatch(h);
        const refreshes = h.refreshCallCount();
        const statusCalls = h.meshStatusCallCount();
        if (kind === 'route') h.navigate('/dashboard');
        else if (kind === 'logout') { h.setSessionGeneration(2); h.el('loginOverlay').classList.remove('hidden'); }
        else if (kind === 'session') h.setSessionGeneration(2);
        else assert.equal(h.closeViaControl(), true);
        h.setApprovalResponse(APPROVED);
        assert.equal(h.pendingTimers(), 0, `${kind}: leaving the page cancels its timer immediately`);
        await h.advance(10 * 60_000);
        assert.equal(h.approvalCalls.length, 0, `${kind}: no check after the page lost ownership`);
        assert.equal(enrollCalls(h).length, 0, `${kind}: no enrollment`);
        assert.equal(h.pendingTimers(), 0, `${kind}: no timer survives`);
        assert.equal(h.refreshCallCount() - refreshes, 0, `${kind}: page exit does not force an extra router refresh`);
        assert.equal(h.meshStatusCallCount() - statusCalls, kind === 'close' ? 1 : 0,
            `${kind}: returning to Mesh performs its normal status read`);
    }

    // An approval answer arriving after logout is discarded.
    const late = joinHarness();
    await joinToWatch(late);
    const slow = deferred();
    late.setApprovalResponse(() => slow.promise);
    await late.advance(30_000);
    assert.equal(late.approvalCalls.length, 1);
    late.setSessionGeneration(2);
    late.el('loginOverlay').classList.remove('hidden');
    slow.resolve(APPROVED);
    await flushTasks();
    assert.equal(enrollCalls(late).length, 0, 'a late approval after logout never enrolls');
    console.log('scenario Z (route/logout/session/close stop the watch; late answers discarded): ok');
}

async function scenarioAA() {
    // Double submission, creation/acceptance failure split, existing blank
    // reuse, and non-actionable targets.
    const d = joinHarness();
    d.setMeshActionAutoResolve(false);
    const modal = await openJoin(d);
    await pasteCode(d);
    attest(d);
    const first = modal.onConfirm();
    await flushTasks();
    assert.equal(await modal.onConfirm(), false, 'a second submit while in flight is refused');
    assert.equal(d.toolCalls.filter(c => c.tool === 'space_create').length, 1);
    assert.equal(d.meshActionCalls.filter(c => c.action === 'accept').length, 1);
    d.settleLastAction({ status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' });
    assert.equal(await first, false);
    assert.ok(d.el('meshJoinWait'));

    const split = joinHarness({ accept: { status: 'error', code: 'claim_rejected', message: 'source rejected the join claim' } });
    const splitModal = await openJoin(split);
    await pasteCode(split);
    attest(split);
    assert.equal(await splitModal.onConfirm(), false);
    await flushTasks();
    const err = split.el('meshAccErr').textContent;
    assert.ok(err.includes(`“${JOIN_SPACE}” was created and is still blank; it was not deleted`), err);
    assert.ok(err.includes('Accept did not confirm success (source rejected the join claim); the pairing may have been recorded'), err);
    assert.deepEqual(split.toolCalls.map(c => c.tool), ['space_create'], 'a created space is never deleted');
    assert.equal(split.previewCalls.length, 2, 'the code is re-reviewed after a split failure');
    assert.equal(split.el('meshJoinWait'), null);

    const noCreate = joinHarness();
    noCreate.setSpaceCreateResponse({ status: 'error', message: 'Space already exists' });
    const ncModal = await openJoin(noCreate);
    await pasteCode(noCreate);
    attest(noCreate);
    assert.equal(await ncModal.onConfirm(), false);
    assert.ok(noCreate.el('meshAccErr').textContent.includes('did not confirm success (Space already exists), so the invitation was not accepted'));
    assert.equal(noCreate.previewCalls.length, 2, 'a creation that did not succeed is re-reviewed');
    assert.equal(noCreate.meshActionCalls.length, 0, 'creation failure stops before accept');

    const existing = joinHarness({ preview: joinPreview('use_existing_blank_space') });
    const exModal = await openJoin(existing);
    await pasteCode(existing);
    attest(existing);
    assert.equal(existing.el('meshAccSubmit').textContent, 'Accept');
    assert.equal(await exModal.onConfirm(), false);
    assert.equal(existing.toolCalls.length, 0, 'an existing blank space is reused, not created');
    assert.equal(existing.meshActionCalls.filter(c => c.action === 'accept').length, 1);

    for (const reason of ['populated_target', 'space_reserved', 'pairing_exists', 'target_unavailable']) {
        const h = joinHarness({ preview: joinPreview(reason, { can_accept_existing: false, can_create_and_accept: false }) });
        const m = await openJoin(h);
        await pasteCode(h);
        attest(h);
        assert.equal(h.el('meshAccSubmit').disabled, true, `${reason}: no confirm`);
        assert.equal(await m.onConfirm(), false);
        assert.equal(h.meshActionCalls.length + h.toolCalls.length, 0, `${reason}: zero mutations`);
    }

    // A preview whose target differs from the signed space is rejected.
    const forged = joinHarness({ preview: joinPreview('create_blank_space', { space_id: 'other' }) });
    const fModal = await openJoin(forged);
    await pasteCode(forged);
    attest(forged);
    assert.ok(forged.el('meshJoinSummary').innerHTML.includes('could not validate'));
    assert.equal(await fModal.onConfirm(), false);
    assert.equal(forged.meshActionCalls.length + forged.toolCalls.length, 0);
    console.log('scenario AA (double submit, create/accept split, reuse, refusals): ok');
}

async function scenarioAB() {
    // Only the latest pasted code can be reviewed and accepted.
    const h = joinHarness();
    h.setPreviewAutoResolve(false);
    const modal = await openJoin(h);
    await pasteCode(h, joinCode({ invitation: 'invitation-a' }));
    await pasteCode(h, joinCode({ invitation: 'invitation-b' }));
    assert.equal(h.previewCalls.length, 1, 'one preview in flight at a time');
    h.settlePreview(0, joinPreview('use_existing_blank_space'));
    await flushTasks();
    assert.equal(h.previewCalls.length, 2);
    assert.equal(h.previewCalls[1].invitation, 'invitation-b');
    assert.equal(h.el('meshAccSubmit').disabled, true, 'the stale answer is never actionable');
    h.settlePreview(1, joinPreview());
    await flushTasks();
    attest(h);
    assert.equal(h.el('meshAccSubmit').textContent, 'Create space & accept');
    assert.equal(await modal.onConfirm(), false);
    assert.equal(h.meshActionCalls.find(c => c.action === 'accept').args.invitation, 'invitation-b');

    // Editing the code after a review invalidates it until re-reviewed.
    const e = joinHarness();
    e.setPreviewAutoResolve(false);
    const eModal = await openJoin(e);
    await pasteCode(e);
    e.settlePreview(0, joinPreview());
    await flushTasks();
    attest(e);
    e.el('meshAccCode').value = joinCode({ invitation: 'edited' });
    assert.equal(await eModal.onConfirm(), false);
    assert.equal(e.meshActionCalls.length + e.toolCalls.length, 0, 'an unreviewed code is never accepted');
    console.log('scenario AB (latest-code-only preview): ok');
}

async function scenarioAC() {
    // Approval refused/lost, enrollment conflicts, transient errors, and
    // already-progressed pairings never trigger an automatic (re)enrollment.
    const cancelled = joinHarness({ approval: { ...PENDING, approval: 'cancelled' } });
    await joinToWatch(cancelled);
    await cancelled.advance(30_000);
    assert.ok(cancelled.el('meshJoinStatus').textContent.includes('cancelled this pairing'));
    await cancelled.advance(20 * 60_000);
    assert.equal(cancelled.approvalCalls.length, 1);
    assert.equal(enrollCalls(cancelled).length, 0);

    const lost = joinHarness({ approval: { status: 'error', code: 'unknown_pair', message: 'unknown target pairing' } });
    await joinToWatch(lost);
    await lost.advance(30_000);
    await lost.advance(20 * 60_000);
    assert.equal(lost.approvalCalls.length, 1, 'a lost pairing stops automatic checks');
    assert.ok(lost.el('meshJoinStatus').textContent.includes('Automatic checks stopped'));

    const transient = joinHarness({ approval: { status: 'error', message: 'Server unreachable' } });
    await joinToWatch(transient);
    await transient.advance(60_000);
    assert.equal(transient.approvalCalls.length, 2, 'a transient failure keeps the bounded cadence');

    const conflict = joinHarness({
        approval: APPROVED,
        enroll: { status: 'error', code: 'resync_required', message: 'target enrollment is incomplete; run resync' },
    });
    await joinToWatch(conflict);
    await conflict.advance(30_000);
    assert.equal(enrollCalls(conflict).length, 1);
    assert.ok(conflict.el('meshJoinErr').textContent.includes('run resync'));
    assert.ok(conflict.el('meshJoinStatus').textContent.includes('not retried automatically'));
    conflict.el('meshJoinCheckNow').dispatch('click');
    await conflict.advance(20 * 60_000);
    assert.equal(enrollCalls(conflict).length, 1, 'a failed enrollment is never retried automatically');
    assert.equal(conflict.approvalCalls.length, 1);

    const stepUp = joinHarness({
        approval: APPROVED,
        enroll: { status: 'error', code: 'step_up_required', stepUp: true },
    });
    await joinToWatch(stepUp);
    await stepUp.advance(30_000);
    const check = stepUp.el('meshJoinCheckNow');
    assert.equal(check.disabled, false, 'a pre-admission refusal keeps the same enrollment page actionable');
    assert.ok(stepUp.el('meshJoinStatus').textContent.includes('After confirming your identity'));
    await stepUp.advance(20 * 60_000);
    assert.equal(enrollCalls(stepUp).length, 1, 'confirmation never retries enrollment automatically');
    stepUp.setMeshActionResponse('enroll', { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 });
    check.dispatch('click');
    await flushTasks();
    assert.equal(stepUp.approvalCalls.length, 2, 'the explicit retry rechecks approval first');
    assert.equal(enrollCalls(stepUp).length, 2);
    assert.ok(stepUp.el('meshJoinStatus').textContent.includes('Enrollment complete'));

    const pending202 = joinHarness({
        approval: APPROVED,
        enroll: { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 202, source_confirmation_pending: true },
    });
    await joinToWatch(pending202);
    await pending202.advance(30_000);
    assert.equal(pending202.el('meshJoinAcks').textContent, 'Acknowledgements: waiting for the source confirmation');

    const busy = joinHarness({ approval: APPROVED });
    await joinToWatch(busy);
    busy.setMeshActionAutoResolve(false);
    await busy.advance(30_000);
    assert.equal(enrollCalls(busy).length, 1);
    busy.el('meshJoinCheckNow').dispatch('click');
    await busy.advance(5 * 60_000);
    assert.equal(busy.approvalCalls.length, 1, 'no observation while enrollment is in flight');
    assert.equal(enrollCalls(busy).length, 1, 'never a second enrollment while one is in flight');
    busy.settleLastAction({ status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 });
    await flushTasks();
    assert.ok(busy.el('meshJoinStatus').textContent.includes('Enrollment complete'));

    const moved = joinHarness({ approval: { status: 'ok', pair_id: JOIN_PAIR, state: 'awaiting_acks', approval: 'not_applicable' } });
    await joinToWatch(moved);
    await moved.advance(30_000);
    await moved.advance(20 * 60_000);
    assert.equal(enrollCalls(moved).length, 0, 'an already-progressed pairing is never enrolled from the watch');
    assert.equal(moved.approvalCalls.length, 1);
    assert.ok(moved.el('meshJoinStatus').textContent.includes('awaiting acks'));

    const retry = joinHarness({
        accept: { status: 'ok', pair_id: JOIN_PAIR, state: 'transferring' },
        approval: { status: 'ok', pair_id: JOIN_PAIR, state: 'transferring', approval: 'not_applicable' },
    });
    await joinToWatch(retry);
    assert.equal(retry.approvalCalls.length, 1, 'a progressed accept retry is observed at once');
    await retry.advance(20 * 60_000);
    assert.equal(enrollCalls(retry).length, 0);
    assert.equal(retry.approvalCalls.length, 1);
    console.log('scenario AC (refused/lost approval, enrollment conflict, no automatic retry): ok');
}

async function scenarioAD() {
    // Round-1 F1: an interrupted Accept of the same signed invitation is
    // retried with the frozen scopes; never created, never re-scoped.
    const h = joinHarness({ preview: joinPreview('retry_claimed_accept', { exists: true, pairing_state: 'claimed' }) });
    const modal = await openJoin(h);
    await pasteCode(h);
    attest(h);
    assert.equal(h.el('meshAccSubmit').textContent, 'Retry accept');
    assert.equal(h.el('meshAccCommit').checked, true, 'the frozen commit scope is shown');
    assert.equal(h.el('meshAccCommit').disabled, true, 'a retry cannot change scopes');
    h.el('meshAccCommit').checked = false;
    assert.equal(await modal.onConfirm(), false);
    assert.equal(h.toolCalls.length, 0, 'a retry never creates a space');
    const accept = h.meshActionCalls.filter(c => c.action === 'accept');
    assert.equal(accept.length, 1);
    assert.equal(JSON.stringify(accept[0].args.scopes), JSON.stringify(['commit', 'read']));
    assert.equal(accept[0].args.target_space_id, JOIN_SPACE);
    assert.ok(h.el('meshJoinWait'), 'a successful retry hands over to the approval watch');

    for (const bad of [
        { requested_scopes: null },
        { requested_scopes: ['commit'] },
        { requested_scopes: ['read', 'admin'] },
        { can_accept_existing: true },
    ]) {
        const forged = joinHarness({ preview: joinPreview('retry_claimed_accept', bad) });
        const m = await openJoin(forged);
        await pasteCode(forged);
        attest(forged);
        assert.equal(await m.onConfirm(), false);
        assert.equal(forged.meshActionCalls.length + forged.toolCalls.length, 0, `invalid retry preview ${JSON.stringify(bad)} is never actionable`);
    }

    // Returning from a stopped watch loads current Mesh status so the pairing
    // and its recovery actions appear in Needs your attention.
    for (const [label, opts] of [
        ['cancelled', { approval: { ...PENDING, approval: 'cancelled' } }],
        ['enroll-error', { approval: APPROVED, enroll: { status: 'error', code: 'resync_required', message: 'run resync' } }],
        ['pending-confirmation', { approval: APPROVED, enroll: { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 202, source_confirmation_pending: true } }],
        ['completed', { approval: APPROVED }],
    ]) {
        const c = joinHarness(opts);
        await joinToWatch(c);
        await c.advance(30_000);
        assert.equal(c.pendingTimers(), 0, `${label}: the watch has stopped`);
        const before = c.meshStatusCallCount();
        assert.equal(c.closeViaControl(), true);
        assert.equal(c.meshStatusCallCount() - before, 1, `${label}: returning to Mesh reads current status`);
    }
    console.log('scenario AD (exact-prefix retry with frozen scopes; return to Mesh reloads status): ok');
}

async function scenarioAE() {
    // Round-2 ledger (R1-F2 sibling): Accept persists the pairing before it
    // contacts the source, so leaving the *form* after any sent Accept makes
    // Needs your attention current — after the request settles if needed.
    const failure = { status: 'error', code: 'claim_rejected', message: 'source rejected the join claim' };
    for (const reason of ['create_blank_space', 'use_existing_blank_space', 'retry_claimed_accept']) {
        const h = joinHarness({ preview: joinPreview(reason), accept: failure });
        const modal = await openJoin(h);
        await pasteCode(h);
        attest(h);
        assert.equal(await modal.onConfirm(), false);
        await flushTasks();
        const before = h.meshStatusCallCount();
        assert.equal(h.closeViaControl(), true);
        assert.equal(h.meshStatusCallCount() - before, 1, `${reason}: return to Mesh reads status after failed Accept`);
    }

    for (const outcome of ['failure', 'success']) {
        const h = joinHarness({ preview: joinPreview('use_existing_blank_space') });
        h.setMeshActionAutoResolve(false);
        const modal = await openJoin(h);
        await pasteCode(h);
        attest(h);
        const pending = modal.onConfirm();
        await flushTasks();
        const before = h.refreshCallCount();
        assert.equal(h.closeViaControl(), true);
        assert.equal(h.refreshCallCount() - before, 0, `${outcome}: no refresh before the in-flight Accept settles`);
        h.settleLastAction(outcome === 'success' ? { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' } : failure);
        assert.equal(await pending, false);
        await flushTasks();
        assert.equal(h.refreshCallCount() - before, 1, `${outcome}: refresh once the dismissed Accept settles`);
        assert.equal(h.el('meshJoinWait'), null, `${outcome}: a left page never reopens as a watch`);
    }

    const untouched = joinHarness();
    await openJoin(untouched);
    await pasteCode(untouched);
    const before = untouched.refreshCallCount();
    assert.equal(untouched.closeViaControl(), true);
    assert.equal(untouched.refreshCallCount() - before, 0, 'no Accept sent, nothing to refresh');

    const moved = joinHarness({ preview: joinPreview('use_existing_blank_space') });
    moved.setMeshActionAutoResolve(false);
    const movedModal = await openJoin(moved);
    await pasteCode(moved);
    attest(moved);
    const pendingMoved = movedModal.onConfirm();
    await flushTasks();
        const movedBefore = moved.refreshCallCount();
        moved.navigate('/dashboard');
        moved.settleLastAction(failure);
        await pendingMoved;
        await flushTasks();
        assert.equal(moved.refreshCallCount() - movedBefore, 0, 'a different route is not refreshed by a detached mutation');
    console.log('scenario AE (form dismissal after a sent Accept refreshes, including in flight): ok');
}

async function scenarioAF() {
    // Round-3 ledger (R1-F2 enrollment sibling) and the complete sweep of
    // mutating requests that can settle after the page is left.
    for (const outcome of ['success', 'failure']) {
        const h = joinHarness({ approval: APPROVED });
        await joinToWatch(h);
        h.setMeshActionAutoResolve(false);
        await h.advance(30_000);
        assert.equal(enrollCalls(h).length, 1);
        const before = h.refreshCallCount();
        const statusBefore = h.meshStatusCallCount();
        assert.equal(h.closeViaControl(), true);
        assert.equal(h.refreshCallCount() - before, 0, `${outcome}: no refresh while enrollment is in flight`);
        assert.equal(h.meshStatusCallCount() - statusBefore, 1, `${outcome}: returning to Mesh performs its normal status read`);
        h.settleLastAction(outcome === 'success'
            ? { status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 }
            : { status: 'error', code: 'resync_required', message: 'run resync' });
        await flushTasks();
        assert.equal(h.refreshCallCount() - before, 1, `${outcome}: refresh once enrollment settles`);
        await h.advance(20 * 60_000);
        assert.equal(enrollCalls(h).length, 1, `${outcome}: never re-enrolled`);
        assert.equal(h.refreshCallCount() - before, 1, `${outcome}: exactly one refresh`);
    }

    for (const change of ['route', 'logout']) {
        const h = joinHarness({ approval: APPROVED });
        await joinToWatch(h);
        h.setMeshActionAutoResolve(false);
        await h.advance(30_000);
        const before = h.refreshCallCount();
        if (change === 'route') h.navigate('/dashboard');
        else h.setSessionGeneration(2);
        h.settleLastAction({ status: 'ok', pair_id: JOIN_PAIR, state: 'active', ack_status: 200 });
        await flushTasks();
        assert.equal(h.refreshCallCount() - before, 0, `${change}: no refresh for a changed route or session`);
        const reported = h.toasts.some(t => t.text.includes(`Enrollment of “${JOIN_SPACE}” returned active`));
        assert.equal(reported, change === 'route', `${change}: the settled enrollment is reported only to the same session`);
    }

    // Route change while Accept is in flight: the outcome is still reported.
    for (const outcome of ['success', 'failure']) {
        const h = joinHarness();
        h.setMeshActionAutoResolve(false);
        const modal = await openJoin(h);
        await pasteCode(h);
        attest(h);
        const pending = modal.onConfirm();
        await flushTasks();
        h.bumpEpoch();
        h.settleLastAction(outcome === 'success'
            ? { status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' }
            : { status: 'error', message: 'source rejected the join claim' });
        assert.equal(await pending, false);
        assert.equal(h.el('meshJoinWait'), null, `${outcome}: no watch on a changed route`);
        const text = h.toasts.map(t => t.text).join(' | ');
        assert.ok(outcome === 'success'
            ? text.includes(`Invitation for “${JOIN_SPACE}” accepted`)
            : text.includes(`“${JOIN_SPACE}” was created and is still blank; it was not deleted. Accept did not confirm success (source rejected the join claim)`), text);
    }

    // Closed while the space is being created: no Accept, but the created
    // blank space is reported instead of silently kept.
    const c = joinHarness();
    const slowCreate = deferred();
    c.setSpaceCreateResponse(() => slowCreate.promise);
    const modal = await openJoin(c);
    await pasteCode(c);
    attest(c);
    const pending = modal.onConfirm();
    await flushTasks();
    c.closeViaControl();
    slowCreate.resolve({ status: 'ok', space_id: JOIN_SPACE });
    assert.equal(await pending, false);
    assert.equal(c.meshActionCalls.length, 0, 'a left page never accepts');
    assert.ok(c.toasts.some(t => t.kind === 'warn' && t.text.includes(`“${JOIN_SPACE}” was created and is still blank`)),
        'a space created after dismissal is reported');
    console.log('scenario AF (dismissal during enrollment or creation settles honestly): ok');
}

async function scenarioAG() {
    // Round-4/5 ledger (R1-F2): a mutating request that did not return
    // success is never reported as a certain negative outcome — a server
    // error can follow a committed side effect. The diagnostic is kept and the
    // operator is sent to an authoritative re-read.
    const lostOrError = [
        ['refused', { status: 'error', message: 'Space already exists' }, 'Space already exists'],
        ['unconfirmed', { status: 'error', transport_unconfirmed: true, message: 'Empty response' }, 'no confirmed response'],
        ['lost', 'reject', 'no confirmed response'],
        ['truncated', { status: 'truncated', message: 'too large' }, 'response truncated'],
    ];
    for (const [label, response, detail] of lostOrError) {
        for (const detach of ['dismiss', 'route', 'attached']) {
            const h = joinHarness();
            const slow = deferred();
            h.setSpaceCreateResponse(() => slow.promise);
            const modal = await openJoin(h);
            await pasteCode(h);
            attest(h);
            const pending = modal.onConfirm();
            await flushTasks();
            if (detach === 'dismiss') h.closeViaControl();
            else if (detach === 'route') h.bumpEpoch();
            if (response === 'reject') slow.reject(new Error('network'));
            else slow.resolve(response);
            assert.equal(await pending, false);
            await flushTasks();
            assert.equal(h.meshActionCalls.length, 0, `${label}/${detach}: Accept never follows an unsuccessful creation`);
            const shown = detach === 'attached' ? h.el('meshAccErr').textContent : h.toasts.map(t => t.text).join(' | ');
            assert.ok(shown.includes(`Creating space “${JOIN_SPACE}” did not confirm success (${detail})`), `${label}/${detach}: ${shown}`);
            assert.ok(shown.includes('The space may exist'), `${label}/${detach}: never claims the space is absent`);
            if (detach === 'attached') assert.equal(h.previewCalls.length, 2, `${label}: re-reviewed`);
        }
    }

    // Accept: transport loss and a generic server error are both "did not
    // confirm success; may have been recorded", with a re-review.
    for (const [lose, detail] of [['reject', 'no confirmed response'], ['unconfirmed', 'no confirmed response'], ['server-500', 'Internal error']]) {
        for (const detach of ['attached', 'dismiss']) {
            const h = joinHarness({ preview: joinPreview('use_existing_blank_space') });
            h.setMeshActionAutoResolve(false);
            const modal = await openJoin(h);
            await pasteCode(h);
            attest(h);
            const pending = modal.onConfirm();
            await flushTasks();
            if (detach === 'dismiss') h.closeViaControl();
            if (lose === 'reject') h.failLastAction(new Error('network'));
            else if (lose === 'unconfirmed') h.settleLastAction({ status: 'error', transport_unconfirmed: true, message: 'Server unreachable' });
            else h.settleLastAction({ status: 'error', message: 'Internal error' });
            assert.equal(await pending, false);
            await flushTasks();
            const shown = detach === 'attached' ? h.el('meshAccErr').textContent : h.toasts.map(t => t.text).join(' | ');
            assert.ok(shown.includes(`Accept did not confirm success (${detail}); the pairing may have been recorded`), `${lose}/${detach}: ${shown}`);
            if (detach === 'attached') assert.equal(h.previewCalls.length, 2, 'the code is re-reviewed to surface Retry accept');
            else assert.ok(h.refreshCallCount() > 0, 'dismissal still refreshes');
        }
    }

    // Enrollment: a peer ACK processed before its response was lost surfaces
    // as a generic server error; never "failed"/"not sent", never retried.
    for (const [kind, settle] of [
        ['server-500-after-ack', h => h.settleLastAction({ status: 'error', message: 'Internal error' })],
        ['typed', h => h.settleLastAction({ status: 'error', code: 'resync_required', message: 'run resync' })],
        ['lost', h => h.failLastAction(new Error('network'))],
    ]) {
        for (const detach of ['attached', 'dismiss']) {
            const h = joinHarness({ approval: APPROVED });
            await joinToWatch(h);
            h.setMeshActionAutoResolve(false);
            await h.advance(30_000);
            if (detach === 'dismiss') h.closeViaControl();
            settle(h);
            await flushTasks();
            if (detach === 'attached') {
                assert.equal(h.el('meshJoinImport').textContent, 'Snapshot import: not confirmed', kind);
                assert.equal(h.el('meshJoinAcks').textContent, 'Acknowledgements: not confirmed', kind);
                assert.ok(h.el('meshJoinStatus').textContent.includes('it may have progressed'), kind);
                assert.ok(h.el('meshJoinErr').textContent.startsWith('Server diagnostic: '), kind);
            } else {
                assert.ok(h.toasts.some(t => t.text.includes(`Enrollment of “${JOIN_SPACE}” did not confirm success`)
                    && t.text.includes('it may have progressed')), kind);
                assert.equal(h.refreshCallCount() > 0, true, `${kind}: dismissal refreshes after settlement`);
            }
            await h.advance(20 * 60_000);
            assert.equal(enrollCalls(h).length, 1, `${kind}/${detach}: never retried`);
        }
    }
    console.log('scenario AG (no negative outcome is asserted for create/accept/enroll; diagnostics kept, re-read offered): ok');
}

async function scenarioAH() {
    // The page owns a second stale-response boundary if route/session events
    // are missed. Exercise it without firing hashchange or session teardown.
    const preview = joinHarness();
    preview.setPreviewAutoResolve(false);
    await openJoin(preview);
    await pasteCode(preview);
    preview.navigateSilently('/dashboard');
    preview.settlePreview(0, joinPreview());
    await flushTasks();
    assert.ok(!preview.el('meshJoinSummary').innerHTML.includes(JOIN_SPACE),
        'a preview that resolves after an unobserved route change never paints an actionable target');

    const accept = joinHarness();
    accept.setMeshActionAutoResolve(false);
    const form = await openJoin(accept);
    await pasteCode(accept);
    attest(accept);
    const pendingAccept = form.onConfirm();
    await flushTasks();
    accept.navigateSilently('/dashboard');
    accept.settleLastAction({ status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' });
    await pendingAccept;
    assert.equal(accept.el('meshJoinWait'), null,
        'a late Accept cannot reopen the page when route teardown was skipped');

    const watch = joinHarness();
    await joinToWatch(watch);
    const lateApproval = deferred();
    watch.setApprovalResponse(() => lateApproval.promise);
    await watch.advance(30_000);
    assert.equal(watch.approvalCalls.length, 1);
    watch.navigateSilently('/dashboard');
    lateApproval.resolve(APPROVED);
    await flushTasks();
    assert.equal(enrollCalls(watch).length, 0,
        'a late approval cannot enroll when route teardown was skipped');

    const watchSession = joinHarness();
    await joinToWatch(watchSession);
    const lateSessionApproval = deferred();
    watchSession.setApprovalResponse(() => lateSessionApproval.promise);
    await watchSession.advance(30_000);
    watchSession.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
    lateSessionApproval.resolve(APPROVED);
    await flushTasks();
    assert.equal(enrollCalls(watchSession).length, 0,
        'a late approval cannot enroll into a replaced session without a session event');

    const session = joinHarness();
    session.setMeshActionAutoResolve(false);
    const sessionForm = await openJoin(session);
    await pasteCode(session);
    attest(session);
    const pendingSessionAccept = sessionForm.onConfirm();
    await flushTasks();
    session.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
    session.settleLastAction({ status: 'ok', pair_id: JOIN_PAIR, state: 'claimed' });
    await pendingSessionAccept;
    assert.equal(session.el('meshJoinWait'), null,
        'a late Accept cannot paint into a replaced session without a session event');
    console.log('scenario AH (form and watch stale-response guards survive missed route/session teardown): ok');
}

async function scenarioAI() {
    // A same-route render still clears the detached one-time code. The shell's
    // Refresh control uses this page-scoped event, so it preserves the form or
    // asks for one fresh approval observation instead of resetting the route.
    const form = joinHarness();
    await openJoin(form);
    await pasteCode(form);
    const oldCode = form.el('meshAccCode');
    const previewCount = form.previewCalls.length;
    form.refreshJoinPage();
    await flushTasks();
    assert.equal(form.el('meshAccCode').value, joinCode(), 'in-place review refresh keeps the pasted code');
    assert.equal(form.previewCalls.length, previewCount + 1, 'in-place refresh revalidates the current invitation');
    form.renderJoinPage();
    await flushTasks();
    assert.equal(oldCode.value, '', 'same-route render clears a detached one-time invitation code');

    const watch = joinHarness();
    await joinToWatch(watch);
    const approvals = watch.approvalCalls.length;
    const timers = watch.pendingTimers();
    watch.refreshJoinPage();
    await flushTasks();
    assert.equal(watch.approvalCalls.length, approvals + 1, 'in-place refresh checks approval now');
    assert.equal(watch.pendingTimers(), timers, 'manual refresh preserves the scheduled watch cadence');
    assert.ok(watch.el('meshJoinWait'), 'refresh leaves the Join page visible');
    console.log('scenario AI (Join refresh preserves form/watch and same-route render clears the code): ok');
}

async function scenarioV() {
    // Every post-await ownership change, including an explicit close of the
    // dialog, suppresses all late preparation effects (dialog error, toast,
    // refresh, and invitation chaining).
    for (const staleKind of ['route', 'session', 'replacement', 'close']) {
        const h = createHarness();
        h.setStatusResponse(statusWithSources([sourceEntry('demo', 'local_only_can_prepare')]));
        h.renderOverview();
        await flushTasks();
        h.act('mesh-prepare-source', { spaceId: 'demo' });
        const dialog = h.dialog();
        h.setMeshActionAutoResolve(false);
        const pending = dialog.confirm({ typed: 'demo', quiesced: true });
        if (staleKind === 'route') h.bumpEpoch();
        else if (staleKind === 'session') h.setIdentity({ client_name: 'admin-2', permissions: ['admin'] });
        else if (staleKind === 'replacement') h.act('mesh-create-invitation', {});
        else assert.equal(h.closeViaControl(), true, 'Prepare close control must remain usable while its POST is pending');
        const publishedBefore = h.published.length;
        h.settleLastAction({ status: 'ok', result: 'prepared', source: sourceEntry('demo', 'ready') });
        assert.equal(await pending, false, `${staleKind} late prepare response must be discarded`);
        assert.equal(h.published.length, publishedBefore, `${staleKind} discard must not repaint the workspace`);
        same(h.toasts, [], `${staleKind} discard must not toast`);
        assert.equal(h.refreshCallCount(), 0, `${staleKind} discard must not refresh`);
        assert.ok(!h.meshActionCalls.some(call => call.action === 'invitation'));
    }
    console.log('scenario V (post-await prepare route/session/dialog/close staleness has no side effects): ok');
}

async function scenarioW() {
    const overview = createHarness();
    overview.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')], {
        pairings: [],
        pairings_truncated: true,
    }));
    overview.renderOverview();
    await flushTasks();
    let view = overview.view();
    assert.equal(view.historyTruncated, true, 'Pairing history is truncated: the absent session is not authoritative');
    same(view.attention, [], 'no action in the loaded slice, never "Every pairing is settled"');
    assert.equal(view.spaces[0].pairingCount, 0, 'a loaded slice count, flagged by historyTruncated');

    const detail = createHarness();
    detail.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')], {
        pairings: [],
        pairings_truncated: true,
    }));
    detail.setMembersResponse({
        status: 'ok', space_id: 'demo', membership_epoch: 0,
        members: [{ node_id: 'node0', display_name: 'local', endpoint: '', fingerprint: '', scopes: null }],
        pairing_metadata_truncated: true,
    });
    detail.renderDetail('demo');
    await flushTasks();
    view = detail.view();
    assert.equal(view.historyTruncated, true, 'the drawer labels its sessions as loaded, not exhaustive');
    same(view.selected.pairings, []);
    assert.equal(view.selected.members.metadataTruncated, true, 'Pairing metadata is truncated: pairing-derived actions may be missing');
    assert.equal(view.selected.members.membershipEpoch, '0', 'membership stays authoritative');
    assert.equal(view.selected.members.rows[0].displayName, 'local');
    console.log('scenario W (bounded diagnostic history is explicitly non-authoritative): ok');
}

async function scenarioX() {
    const h = createHarness();
    const unsafeBackendReason = '<img src=x onerror=alert(1)>';
    h.setStatusResponse(statusWithSources([], {
        pairings: [{
            pair_id: 'pair_blocked', role: 'source', state: 'blocked_recovery',
            space_id: 'demo', updated_at_ms: 3000, next_action: 'evict',
            granted_scopes: ['read'],
        }],
        source_readiness_unavailable: true,
        source_readiness_truncated: true,
        source_readiness_unavailable_reason: unsafeBackendReason,
    }));

    h.renderOverview();
    await flushTasks();
    let view = h.view();
    assert.equal(view.readinessUnavailable, true, 'Source readiness is unavailable');
    assert.ok(view.readinessNotice.includes('bounded source inventory limit was exceeded'));
    assert.ok(!JSON.stringify(view).includes(unsafeBackendReason), 'backend reason must never render verbatim');
    same(view.spaces.map(row => [row.spaceId, row.readiness.label]), [['demo', 'Unknown']],
        'unavailable readiness is not an empty source inventory, and is never ready');
    assert.equal(view.canCreate, false, 'Create must be hidden while readiness is unavailable');
    assert.ok(view.spaces.every(row => row.sourceAction === null), 'Prepare must be hidden while readiness is unavailable');
    assert.equal(view.canJoin, true, 'Join stays available: it does not depend on source readiness');
    same(actionKeys(attentionRow(view, 'pair_blocked')), ['evict'], 'pairing history and blocked recovery action must remain available');

    h.renderDetail('demo');
    await flushTasks();
    view = h.view();
    assert.equal(view.selected.readiness.label, 'Unknown');
    same(actionKeys(selectedPairing(view, 'pair_blocked')), ['evict'], 'detail recovery action must remain available');
    assert.equal(view.selected.canInvite, false);
    assert.equal(view.selected.sourceAction, null);
    assert.ok(!JSON.stringify(view).includes(unsafeBackendReason));
    console.log('scenario X (source-readiness degradation preserves recovery without source actions): ok');
}

async function scenarioAL() {
    // R1-F1: a displayed one-time code is shown once. Browser activity renews
    // the identity object without ending the session, so the navigation lock
    // keeps holding; an actual route exit destroys the code, and returning to
    // Mesh never displays it again.
    const browserIdentity = { auth_mode: 'browser', user_id: 'user-1', session_id: 'session-1', operator_scope: 'deployment_operator', permissions: [] };
    const h = createHarness();
    h.setIdentity(browserIdentity);
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    h.renderOverview();
    await flushTasks();
    h.act('mesh-create-invitation', {});
    await h.dialog().confirm({ spaceId: 'demo' });
    const secret = h.dialog();
    const node = h.bindSecretNode();
    const code = node.textContent;
    assert.ok(code.length > 10);

    h.setIdentity({ ...browserIdentity, expires_at_utc: '2027-01-01T01:00:00Z' }); // activity renewal
    h.leave('/dashboard');
    assert.equal(h.location.hash, '#/mesh', 'activity renewal keeps the navigation lock');
    assert.equal(h.dialog() && h.dialog().kind, 'secret', 'the code stays displayed under the lock');
    assert.equal(node.textContent, code);

    h.setIdentity({ ...browserIdentity, session_id: 'session-2' }); // the session itself ended
    h.leave('/dashboard');
    assert.equal(h.location.hash, '#/dashboard', 'an ended session releases the lock');
    assert.equal(node.textContent, '', 'route exit clears the displayed code');
    secret.bindCode(node);
    assert.equal(node.textContent, '', 'a re-mount after route exit has no code to show');
    h.setIdentity(browserIdentity);
    h.leave('/mesh');
    await flushTasks();
    assert.equal(h.dialog(), null, 'returning to Mesh never displays the code again');
    assert.ok(!JSON.stringify(h.published).includes(code));

    // The same rule applies to a Create still in flight: a route exit closes
    // it, releases its lock and its late answer never displays a code.
    const pending = createHarness();
    pending.setIdentity(browserIdentity);
    pending.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    pending.renderOverview();
    await flushTasks();
    pending.act('mesh-create-invitation', {});
    pending.setMeshActionAutoResolve(false);
    const inFlight = pending.dialog().confirm({ spaceId: 'demo' });
    pending.setIdentity({ ...browserIdentity, expires_at_utc: '2027-01-01T01:00:00Z' });
    pending.leave('/dashboard');
    assert.equal(pending.location.hash, '#/mesh', 'activity renewal keeps the pre-POST lock');
    assert.equal(pending.dialog().kind, 'create');
    pending.setIdentity({ ...browserIdentity, session_id: 'session-2' });
    pending.leave('/dashboard');
    assert.equal(pending.location.hash, '#/dashboard');
    pending.settleLastAction({ status: 'ok', secret: 'LATE', invitation: 'LATE-INVITATION', source_endpoint: 'https://late.test', source_fingerprint: 'hm1:' + 'b'.repeat(64) });
    assert.equal(await inFlight, false);
    pending.setIdentity(browserIdentity);
    pending.leave('/mesh');
    await flushTasks();
    assert.equal(pending.dialog(), null, 'no dialog or code survives the route exit');
    assert.ok(!JSON.stringify(pending.published).includes('LATE'));

    // Activity renewal while the Create is in flight is the same session: its
    // answer still shows the code once.
    const renewed = createHarness();
    renewed.setIdentity(browserIdentity);
    renewed.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')]));
    renewed.renderOverview();
    await flushTasks();
    renewed.act('mesh-create-invitation', {});
    renewed.setMeshActionAutoResolve(false);
    const renewedPending = renewed.dialog().confirm({ spaceId: 'demo' });
    renewed.setIdentity({ ...browserIdentity, expires_at_utc: '2027-01-01T01:00:00Z' });
    renewed.settleLastAction({ status: 'ok', secret: 'RENEWED', invitation: 'RENEWED-INVITATION', source_endpoint: 'https://a.test', source_fingerprint: 'hm1:' + 'a'.repeat(64) });
    assert.equal(await renewedPending, false);
    assert.equal(renewed.dialog().kind, 'secret', 'activity renewal never discards an issued code');
    console.log('scenario AL (R1-F1: activity renewal keeps the lock; route exit destroys the one-time code): ok');
}

async function scenarioAK() {
    // #1875: selection is the route. Opening a space reads its members once;
    // leaving it never re-reads them, and an invalid id is refused without a
    // read. Every published view is free of secrets and functions only carry
    // controller callbacks.
    const h = createHarness();
    let membersReads = 0;
    h.setStatusResponse(statusWithSources([sourceEntry('demo', 'ready')], {
        pairings: [{ pair_id: 'pair_owner', role: 'source', state: 'active', space_id: 'demo', updated_at_ms: 5,
            target_fingerprint: 'hm1:' + 'b'.repeat(64), granted_scopes: ['read'] }],
    }));
    h.setMembersResponse({
        get status() { membersReads += 1; return 'ok'; }, space_id: 'demo', membership_epoch: 7,
        members: [{ node_id: 'b', display_name: 'peer-b', endpoint: 'https://b.test', fingerprint: 'hm1:' + 'b'.repeat(64), scopes: ['read', 'commit'] }],
    });
    h.renderOverview();
    await flushTasks();
    assert.equal(membersReads, 0, 'the workspace alone reads no members');
    h.renderDetail('demo');
    await flushTasks();
    const selected = h.view().selected;
    assert.equal(membersReads, 1, 'the selected space reads its members once');
    assert.equal(selected.canInvite, true, 'a ready selected space offers its own Create');
    same(selected.members.rows[0], {
        displayName: 'peer-b', fingerprint: 'hm1:' + 'b'.repeat(64), endpoint: 'https://b.test',
        scopes: ['read', 'commit'], evictPairId: 'pair_owner',
    }, 'force-evict is offered only for the member owned by an active source session');
    h.view().closeDetail();
    assert.equal(h.location.hash, '#/mesh', 'closing the drawer returns to the workspace route');
    h.renderOverview();
    await flushTasks();
    assert.equal(h.view().selected, null);
    assert.equal(membersReads, 1, 'closing the drawer never re-reads members');

    h.renderDetail('bad id!');
    await flushTasks();
    same(h.view().selected, { spaceId: 'bad id!', invalid: true });
    assert.equal(membersReads, 1, 'an invalid id is refused without a members read');
    for (const view of h.published) {
        for (const [key, value] of Object.entries(view)) {
            if (typeof value === 'function') assert.equal(key, 'closeDetail', `only controller callbacks are published (${key})`);
        }
    }
    console.log('scenario AK (route selection, members budget, owned force-evict, invalid id): ok');
}

async function scenarioAJ() {
    // #1765: the activity endpoint refreshes identity presentation, not the
    // native session. A late preview must survive only that exact continuity.
    const identity = {auth_mode:'browser', user_id:'user-1', session_id:'session-1',
        operator_scope:'deployment_operator', permissions:['read']};
    for (const [change, patch] of [
        ['activity', {expires_at_utc:'2027-01-01T01:00:00Z'}],
        ['user', {user_id:'user-2'}], ['rotation', {session_id:'session-2'}],
        ['operator', {operator_scope:'none'}], ['mode', {auth_mode:'legacy'}],
    ]) {
        const h = joinHarness();
        h.setIdentity(identity);
        h.setPreviewAutoResolve(false);
        await openJoin(h);
        await pasteCode(h);
        h.setIdentity({...identity, ...patch});
        h.settlePreview(0, joinPreview());
        await flushTasks();
        attest(h);
        assert.equal(h.el('meshAccSubmit').disabled, change !== 'activity', `${change}: native identity continuity`);
    }
    console.log('scenario AJ (native activity refresh preserves exact session continuity): ok');
}

async function main() {
    await scenarioA();
    await scenarioB();
    await scenarioC();
    await scenarioD();
    await scenarioE();
    await scenarioF();
    await scenarioG();
    await scenarioH();
    await scenarioI();
    await scenarioJ();
    await scenarioK();
    await scenarioL();
    await scenarioM();
    await scenarioN();
    await scenarioO();
    await scenarioP();
    await scenarioQ();
    await scenarioR();
    await scenarioS();
    await scenarioT();
    await scenarioU();
    await scenarioV();
    await scenarioW();
    await scenarioX();
    await scenarioY();
    await scenarioZ();
    await scenarioAA();
    await scenarioAB();
    await scenarioAC();
    await scenarioAD();
    await scenarioAE();
    await scenarioAF();
    await scenarioAG();
    await scenarioAH();
    await scenarioAI();
    await scenarioAJ();
    await scenarioAK();
    await scenarioAL();
    console.log('admin mesh runtime: ok');
}

main().catch(err => { console.error(err); process.exit(1); });
