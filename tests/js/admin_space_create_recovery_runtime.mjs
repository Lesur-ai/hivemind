import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const viewPath = process.argv[2];
assert.ok(viewPath, 'spaces view path is required');

// #1876: the recovery contract reaches the DS dialog as typed snapshot fields. A recovery
// action that names grant recovery is flagged so the dialog states that this console never sends it.
const action = 'Inspect then retry space_delete(recover_access_grants=True).';
const partial = {
    status: 'partial',
    recovery_required: true,
    message: 'A previous deletion left access grants behind.',
    recovery: { retry_safe: true, action },
};
const identity = { auth_type: 'token', permissions: ['read', 'write', 'manage'] };
const calls = [];
let latest = null;
let render;
let openCreate;
const mount = { isConnected: true };
const content = { innerHTML: '', querySelector: () => mount };

const context = {
    console,
    document: { getElementById: () => null, querySelectorAll: () => [], addEventListener() {} },
    HivemindLegacyHost: { spacesView: { external: () => true, publish(view) { latest = view; } } },
    _ctx: () => ({ identity }),
    currentSessionGeneration: () => 1,
    sessionGenerationIsCurrent: generation => generation === 1,
    AdminRouter: { epoch: 17, refresh() {}, go() {} },
    AdminViews: { register(name, fn) { render = fn; } },
    registerAction(name, fn) { if (name === 'spaces-open-create') openCreate = fn; },
    callTool: async (tool, args) => {
        calls.push({ tool, args });
        if (tool === 'space_create') return partial;
        if (tool === 'ontology_list') return { status: 'ok', ontologies: [] };
        if (tool === 'space_list') return { status: 'ok', spaces: [], total: 0 };
        return { status: 'ok', lanes: [] };
    },
    showToast() {},
    setTimeout, clearTimeout,
    esc: value => String(value ?? ''),
    icon: () => '',
};

vm.createContext(context);
vm.runInContext(fs.readFileSync(viewPath, 'utf8'), context, { filename: viewPath });
render(content, {}, { epoch: 17, identity });
openCreate();
await Promise.resolve();
assert.ok(latest.snapshot.create, 'Create space opens the dialog');
latest.submitCreate(latest.snapshot.create.id, {
    spaceId: 'reused-space', description: 'restored description', rules: '# Rules' });
await new Promise(resolve => setImmediate(resolve));

const creates = calls.filter(call => call.tool === 'space_create');
assert.equal(creates.length, 1);
assert.equal(JSON.stringify(creates[0].args), JSON.stringify({
    space_id: 'reused-space',
    description: 'restored description',
    rules: '# Rules',
}));
const create = latest.snapshot.create;
assert.equal(create.phase, 'recovery');
assert.equal(create.recovery.action, action);
assert.equal(create.recovery.retrySafe, true);
assert.equal(create.recovery.grantRecoveryIsCliOnly, true);
assert.equal(JSON.stringify(creates[0].args).includes('recover_access_grants'), false);

console.log('admin space create recovery runtime: ok');
