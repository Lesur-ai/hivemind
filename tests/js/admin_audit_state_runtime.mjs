import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const viewPath = process.argv[2];
assert.ok(viewPath, 'views-audit.js path is required');

const source = fs.readFileSync(viewPath, 'utf8');
const stateDeclaration = 'const viewState = new WeakMap();';
assert.equal(source.split(stateDeclaration).length - 1, 1);
const instrumentedSource = source.replace(
    stateDeclaration,
    'const viewState = globalThis.__auditViewState = new WeakMap();',
);

// The view reads `identityIsOperator` from the legacy host (#1618). Load that
// function's real source rather than a stub, so the harness cannot drift from it.
const hostSource = fs.readFileSync(path.join(path.dirname(viewPath), 'legacy-host.js'), 'utf8');
const operatorStart = hostSource.indexOf('function identityIsOperator(');
assert.ok(operatorStart >= 0, 'identityIsOperator must stay a legacy host function');
const operatorSource = hostSource.slice(operatorStart, hostSource.indexOf('\n}\n', operatorStart) + 3);

const successfulResponse = Object.freeze({
    status: 'ok',
    entries: [{
        ts: '2026-07-13T14:52:03Z',
        event: 'admin_tool_call',
        tool: 'admin_audit_recent',
        arguments_keys: ['limit'],
        client: 'console-admin',
        auth_type: 'stored',
    }],
    total: 1,
    capacity: 500,
    scope_note: 'local scope',
});

function escapeHtml(value) {
    return String(value)
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
}

// `designSystem`: the React owner is attached to the host's audit surface
// (#1482), so the controller publishes models instead of writing markup.
function createHarness({ designSystem = false } = {}) {
    let registeredRender = null;
    const published = [];
    const responses = [];
    const calls = [];
    const handlers = {};
    const resultSlot = { innerHTML: '' };
    const refreshButton = { disabled: false };

    const root = {
        isConnected: true,
        querySelector(selector) {
            if (selector === '[data-audit-results]') return resultSlot;
            if (selector === '[data-audit-action="refresh"]') return refreshButton;
            return null;
        },
        addEventListener(type, handler) {
            handlers[type] = handler;
        },
        contains() {
            return true;
        },
    };

    const contentEl = {
        innerHTML: '',
        querySelector(selector) {
            return selector === '.audit-view' ? root : null;
        },
        get firstElementChild() {
            return designSystem && this.innerHTML === '<div id="auditPage"></div>' ? root : null;
        },
    };

    const context = {
        console,
        AdminRouter: { epoch: 1 },
        HivemindLegacyHost: {
            auditView: {
                external: () => designSystem,
                publish(view) {
                    assert.ok(designSystem, 'the legacy presentation publishes nothing');
                    published.push(Object.freeze({ ...view }));
                },
            },
        },
        AdminViews: {
            register(name, render) {
                assert.equal(name, 'audit');
                registeredRender = render;
            },
        },
        callTool: async (tool, args) => {
            calls.push({ tool, args });
            assert.ok(responses.length > 0, 'unexpected audit request');
            return await responses.shift();
        },
        dataTable: (_headers, rows) => `TABLE:${rows}`,
        esc: escapeHtml,
        icon: () => '',
        pageHeader: (title, actions = '') => `HEADER:${title}:${actions}`,
        panel: body => `PANEL:${body}`,
        pill: (_kind, label) => `PILL:${label}`,
        renderTimestamp: value => `TIME:${value}`,
        stateEmpty: options => `EMPTY:${options.title}`,
        stateError: options => `ERROR:${options.message || options.title}`,
        stateLoading: () => 'LOADING',
        stateUnavailable: reason => `UNAVAILABLE:${reason}`,
    };
    vm.createContext(context);
    vm.runInContext(`let _currentIdentity = {};\n${operatorSource}`, context, { filename: 'legacy-host.js#identityIsOperator' });
    vm.runInContext(instrumentedSource, context, { filename: viewPath });
    assert.equal(typeof registeredRender, 'function');

    return {
        calls,
        enqueue(response) {
            responses.push(response);
        },
        context,
        published,
        root,
        last() {
            return published[published.length - 1];
        },
        renderAdmin(identity = { client_name: 'console-admin', permissions: ['read', 'write', 'admin'] }, signal = undefined) {
            registeredRender(contentEl, {}, { epoch: context.AdminRouter.epoch, identity, signal });
        },
        clickRefresh() {
            const target = {
                closest(selector) {
                    return selector === '[data-audit-action="refresh"]'
                        ? refreshButton
                        : null;
                },
            };
            handlers.click({ target, preventDefault() {} });
        },
        inputFilter(value) {
            const input = {
                value,
                dataset: { auditFilter: 'client' },
                closest(selector) {
                    return selector === '[data-audit-filter]' ? this : null;
                },
            };
            handlers.input({ target: input });
        },
        html() {
            return resultSlot.innerHTML;
        },
        state() {
            return context.__auditViewState.get(root);
        },
    };
}

async function flushAsyncWork() {
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
}

async function successThenFailureThenFilter() {
    const harness = createHarness();
    harness.enqueue(successfulResponse);
    harness.renderAdmin();
    await flushAsyncWork();
    assert.match(harness.html(), /TABLE:/);

    harness.enqueue({ status: 'error', message: 'backend unavailable' });
    harness.clickRefresh();
    await flushAsyncWork();
    assert.equal(harness.html(), 'ERROR:backend unavailable');
    assert.deepEqual(Array.from(harness.state().entries), []);
    assert.equal(harness.state().phase, 'error');
    assert.equal(harness.state().total, '—');
    assert.equal(harness.state().capacity, '—');
    assert.equal(harness.state().scopeNote, '');

    const failedHtml = harness.html();
    harness.inputFilter('does-not-match-old-data');
    assert.equal(harness.html(), failedHtml);
}

async function successThenPendingThenFilter() {
    const harness = createHarness();
    harness.enqueue(successfulResponse);
    harness.renderAdmin();
    await flushAsyncWork();
    assert.match(harness.html(), /TABLE:/);

    let finishPending;
    const pendingResponse = new Promise(resolve => {
        finishPending = resolve;
    });
    harness.enqueue(pendingResponse);
    harness.clickRefresh();
    assert.equal(harness.html(), 'LOADING');
    assert.equal(harness.state().phase, 'loading');

    harness.inputFilter('does-not-match-old-data');
    assert.equal(harness.html(), 'LOADING');

    finishPending({ status: 'error', message: 'eventual failure' });
    await flushAsyncWork();
    assert.equal(harness.html(), 'ERROR:eventual failure');
    assert.deepEqual(Array.from(harness.state().entries), []);
    assert.equal(harness.state().phase, 'error');
}

async function initialFailureThenFilter() {
    const harness = createHarness();
    harness.enqueue({ status: 'error', message: 'initial failure' });
    harness.renderAdmin();
    await flushAsyncWork();
    assert.equal(harness.html(), 'ERROR:initial failure');

    const failedHtml = harness.html();
    harness.inputFilter('anything');
    assert.equal(harness.html(), failedHtml);
    assert.doesNotMatch(harness.html(), /No events recorded/);
}

// #1618: a signed-in browser session carries `read` and the operator capability, never `admin`.
async function browserSessionByCapability() {
    const session = scope => ({ client_name: 'owner@example.org', auth_mode: 'browser', permissions: ['read'], operator_scope: scope });
    const operator = createHarness();
    operator.enqueue(successfulResponse);
    operator.renderAdmin(session('deployment_operator'));
    await flushAsyncWork();
    // Arguments are built inside the vm realm: compare their serialized form.
    assert.deepEqual(JSON.parse(JSON.stringify(operator.calls)), [{ tool: 'admin_audit_recent', args: { limit: 500 } }]);
    assert.match(operator.html(), /TABLE:/);

    // Not an operator: no request is sent, and the reason names the capability, not a token.
    const ordinary = createHarness();
    ordinary.renderAdmin(session('none'));
    await flushAsyncWork();
    assert.deepEqual(ordinary.calls, []);
    assert.equal(ordinary.html(), 'UNAVAILABLE:Requires deployment operator access');

    // A server refusal (grant removed meanwhile) is shown as the server worded it.
    const revoked = createHarness();
    revoked.enqueue({ status: 'error', code: 'access_denied', message: 'This function needs deployment operator access' });
    revoked.renderAdmin(session('deployment_operator'));
    await flushAsyncWork();
    assert.equal(revoked.html(), 'ERROR:This function needs deployment operator access');

    // A read-token session keeps its own message and sends nothing.
    const token = createHarness();
    token.renderAdmin({ client_name: 'reader', permissions: ['read'] });
    await flushAsyncWork();
    assert.deepEqual(token.calls, []);
    assert.equal(token.html(), 'UNAVAILABLE:Requires admin permission');
}

// #1482: the design-system presentation receives display-ready models only.
async function designSystemLoadFilterRefreshAndFailure() {
    const harness = createHarness({ designSystem: true });
    harness.enqueue(successfulResponse);
    harness.renderAdmin();
    assert.equal(harness.last().phase, 'loading');
    assert.equal(harness.last().mount, harness.root);
    assert.deepEqual(Array.from(harness.last().entries), []);
    await flushAsyncWork();
    const loaded = harness.last();
    assert.equal(loaded.phase, 'loaded');
    assert.equal(loaded.identity, 'admin');
    assert.deepEqual(JSON.parse(JSON.stringify(loaded.entries)), successfulResponse.entries);
    assert.deepEqual([loaded.fetched, loaded.total, loaded.capacity, loaded.scopeNote], [1, '1', '500', 'local scope']);
    assert.equal(harness.html(), '', 'no legacy markup is written');

    // Literal, case-insensitive filters applied here; no request.
    loaded.onFilter('client', 'CONSOLE-A');
    assert.equal(harness.last().entries.length, 1);
    harness.last().onFilter('tool', '.*');
    assert.deepEqual([harness.last().entries.length, harness.last().fetched], [0, 1]);
    assert.deepEqual(JSON.parse(JSON.stringify(harness.last().filters)), { event: '', tool: '.*', client: 'CONSOLE-A' });
    harness.last().onFilter('tool', '');
    harness.last().onFilter('unknown', 'x');
    assert.deepEqual(JSON.parse(JSON.stringify(harness.last().filters)), { event: '', tool: '', client: 'CONSOLE-A' });
    assert.equal(harness.calls.length, 1);

    // A pending refresh never republishes the previous payload, even with filters edited meanwhile.
    let finishPending;
    harness.enqueue(new Promise(resolve => { finishPending = resolve; }));
    harness.last().onRefresh();
    harness.last().onRefresh(); // a second press while loading sends nothing
    assert.equal(harness.calls.length, 2);
    assert.equal(harness.last().phase, 'loading');
    harness.last().onFilter('client', '');
    assert.deepEqual([harness.last().entries.length, harness.last().fetched], [0, 0]);
    finishPending({ status: 'error', message: 'eventual failure' });
    await flushAsyncWork();
    const failed = harness.last();
    assert.equal(failed.phase, 'error');
    assert.deepEqual(JSON.parse(JSON.stringify(failed.notice)), { kind: 'error', message: 'eventual failure' });
    assert.deepEqual([failed.entries.length, failed.total, failed.capacity, failed.scopeNote], [0, '—', '—', '']);
    assert.deepEqual(Array.from(harness.state().entries), []);

    for (const [response, kind, message] of [
        [{ status: 'rate_limited', message: 'Too many requests.' }, 'unavailable', 'Too many requests.'],
        [{ status: 'truncated' }, 'unavailable', 'Audit data is unavailable.'],
        [{ status: 'ok', total: 3 }, 'error', 'The audit response did not include an entries list.'],
        [null, 'error', 'The audit tool returned an unexpected response.'],
        [() => Promise.reject(new Error('network down')), 'error', 'network down'],
    ]) {
        harness.enqueue(typeof response === 'function' ? response() : response);
        harness.last().onRefresh();
        await flushAsyncWork();
        assert.deepEqual(JSON.parse(JSON.stringify(harness.last().notice)), { kind, message });
        assert.equal(harness.last().entries.length, 0);
    }
}

async function designSystemIdentityGate() {
    for (const [identity, kind, denial] of [
        [null, 'missing', 'Identity unavailable.'],
        [{ client_name: 'reader', permissions: ['read', 'write'] }, 'non-admin', 'Requires admin permission'],
        [{ client_name: 'owner@example.org', auth_mode: 'browser', permissions: ['read'], operator_scope: 'none' }, 'non-admin', 'Requires deployment operator access'],
    ]) {
        const harness = createHarness({ designSystem: true });
        harness.renderAdmin(identity);
        await flushAsyncWork();
        assert.deepEqual(harness.calls, []);
        assert.equal(harness.published.length, 1);
        assert.deepEqual([harness.last().identity, harness.last().denial, harness.last().phase], [kind, denial, 'idle']);
    }
}

// A reply that lands after the route changed publishes nothing; the route's end
// clears the model only while it is still the latest audit presentation.
async function designSystemLateReplyAndTeardown() {
    const harness = createHarness({ designSystem: true });
    const first = new EventTarget();
    let finish;
    harness.enqueue(new Promise(resolve => { finish = resolve; }));
    harness.renderAdmin(undefined, first);
    const before = harness.published.length;
    harness.context.AdminRouter.epoch = 2;
    finish(successfulResponse);
    await flushAsyncWork();
    assert.equal(harness.published.length, before);
    first.dispatchEvent(new Event('abort'));
    assert.deepEqual(JSON.parse(JSON.stringify(harness.last())), { mount: null });

    // Route A ends after route B rendered (late teardown): B's model stays.
    const routeA = new EventTarget(), routeB = new EventTarget();
    harness.enqueue(successfulResponse);
    harness.renderAdmin(undefined, routeA);
    harness.enqueue(successfulResponse);
    harness.renderAdmin(undefined, routeB);
    await flushAsyncWork();
    const current = harness.published.length;
    routeA.dispatchEvent(new Event('abort'));
    assert.equal(harness.published.length, current);
    routeB.dispatchEvent(new Event('abort'));
    assert.deepEqual(JSON.parse(JSON.stringify(harness.last())), { mount: null });
}

await successThenFailureThenFilter();
await successThenPendingThenFilter();
await initialFailureThenFilter();
await browserSessionByCapability();
await designSystemLoadFilterRefreshAndFailure();
await designSystemIdentityGate();
await designSystemLateReplyAndTeardown();
console.log('admin audit state runtime: ok');
