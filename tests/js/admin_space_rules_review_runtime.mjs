// #603 rules review: diff, backup-then-save ordering, failure and
// concurrent-change paths of the real space-detail view in a node:vm harness.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const viewPath = process.argv[2];
assert.ok(viewPath, 'space-detail view path is required');

const esc = value => String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#x27;');
const unescape = value => value.replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&quot;', '"')
    .replaceAll('&#x27;', "'").replaceAll('&amp;', '&');

function element(id, extra = {}) {
    const classes = new Set();
    return {
        id, innerHTML: '', textContent: '', hidden: false, disabled: false, readOnly: false, checked: false, value: '',
        dataset: {}, style: {}, attributes: {},
        classList: {
            toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
            add(name) { classes.add(name); },
            contains(name) { return classes.has(name); },
        },
        setAttribute(name, value) { this.attributes[name] = String(value); },
        ...extra,
    };
}

let elements = new Map();
let modal = null;
const toasts = [];
const calls = [];
let script = {};
const timers = [];

function scripted(tool, args) {
    calls.push({ tool, args });
    const queue = script[tool];
    assert.ok(queue && queue.length, `unexpected ${tool} call`);
    const next = queue.shift();
    return typeof next === 'function' ? next(args) : next;
}

const context = {
    console,
    esc,
    icon: () => '',
    renderMarkdown: value => `<md>${esc(value)}</md>`,
    serverMessage: msg => (msg ? `<server>${esc(msg)}</server>` : ''),
    stateEmpty: opts => `<empty>${esc(opts.title)}</empty>`,
    stateLoading: label => `<loading>${esc(label)}</loading>`,
    stateError: opts => `<error>${esc(opts.title)}</error>`,
    stateUnavailable: text => `<unavailable>${esc(text)}</unavailable>`,
    fmtSize: bytes => `${bytes} B`,
    sessionGenerationIsCurrent: () => true,
    setTimeout: fn => { timers.push(fn); return timers.length; },
    document: {
        addEventListener() {},
        getElementById: id => elements.get(id) || null,
        querySelector: selector => (selector === '#adminModal .modal-card' ? elements.get('__card') : null),
        querySelectorAll: selector => (selector === '#sdRulesModes [data-mode]' ? ['edit', 'changes', 'preview'].map(mode => elements.get(`__mode-${mode}`)) : []),
    },
    registerAction() {},
    AdminViews: { register() {} },
    AdminRouter: { epoch: 7, go() {} },
    showModal(title, body, label, onConfirm) {
        elements = new Map(elements);
        const id = /data-editor="(\d+)"/.exec(body)[1];
        const text = unescape(/<textarea id="sdRulesInput"[^>]*>([\s\S]*?)<\/textarea>/.exec(body)[1]);
        for (const name of ['sdRulesChanges', 'sdRulesPreview', 'sdRulesCounts', 'sdRulesStatus', 'sdRulesCounter', '__card']) elements.set(name, element(name));
        elements.set('sdRulesEditor', element('sdRulesEditor', { dataset: { editor: id } }));
        elements.set('sdRulesInput', element('sdRulesInput', { value: text }));
        elements.set('sdRulesBackup', element('sdRulesBackup', { checked: body.includes('id="sdRulesBackup" checked') }));
        elements.set('modalConfirmBtn', element('modalConfirmBtn', { textContent: label }));
        elements.set('adminModal', element('adminModal', { style: { display: 'flex' } }));
        for (const mode of ['edit', 'changes', 'preview']) elements.set(`__mode-${mode}`, element(mode, { dataset: { mode } }));
        modal = { title, body, label, onConfirm };
    },
    callTool: async (tool, args) => scripted(tool, args),
    showToast(kind, message) { toasts.push({ kind, message }); },
};
vm.createContext(context);
const source = fs.readFileSync(viewPath, 'utf8');
const instrumented = source.replace(
    "AdminViews.register('space-detail', render);",
    'globalThis.__rules = { diffRuleLines, renderRulesDiff, openRulesEditor, setRulesEditorMode, active: () => activeRulesEditor, setCurrentView: value => { currentView = value; } };',
);
vm.runInContext(instrumented, context, { filename: viewPath });
const rules = context.__rules;
const plain = value => JSON.parse(JSON.stringify(value));
assert.ok(rules, 'rules instrumentation failed');

// ── Diff correctness ──
{
    const same = rules.diffRuleLines('a\nb\nc', 'a\nb\nc');
    assert.equal(same.added, 0);
    assert.equal(same.removed, 0);
    assert.equal(same.rows.every(row => row.type === 'same'), true);

    const edit = rules.diffRuleLines('## Rules\n- keep\n- merge weekly\n- 4 KB\n- never drop', '## Rules\n- keep\n- merge per milestone\n- 6 KB\n- never drop\n- tag agent');
    assert.equal(edit.added, 3);
    assert.equal(edit.removed, 2);
    assert.deepEqual(plain(edit.rows.map(row => [row.type, row.left, row.right])), [
        ['same', '## Rules', '## Rules'],
        ['same', '- keep', '- keep'],
        ['change', '- merge weekly', '- merge per milestone'],
        ['change', '- 4 KB', '- 6 KB'],
        ['same', '- never drop', '- never drop'],
        ['change', null, '- tag agent'],
    ]);
    assert.deepEqual(plain(edit.rows.map(row => [row.oldLine, row.newLine])), [[1, 1], [2, 2], [3, 3], [4, 4], [5, 5], [null, 6]]);

    const removeOnly = rules.diffRuleLines('x\ny\nz', 'x\nz');
    assert.equal(removeOnly.added, 0);
    assert.equal(removeOnly.removed, 1);
    assert.deepEqual(plain(removeOnly.rows[1]), { type: 'change', left: 'y', right: null, oldLine: 2, newLine: null });

    const insertMiddle = rules.diffRuleLines('a\nc', 'a\nb\nc');
    assert.equal(insertMiddle.added, 1);
    assert.equal(insertMiddle.removed, 0);

    // Hostile Markdown is diffed and rendered as escaped text only.
    const hostile = rules.diffRuleLines('# Safe', '# Safe\n<script>alert(1)</script>\n<img src=x onerror="steal()">');
    assert.equal(hostile.added, 2);
    const html = rules.renderRulesDiff(hostile);
    assert.equal(html.includes('<script>'), false, 'script must not render as markup');
    assert.equal(html.includes('<img'), false, 'img must not render as markup');
    assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
    assert.ok(html.includes('&lt;img src=x onerror=&quot;steal()&quot;&gt;'));
    assert.ok(html.includes('Current') && html.includes('New'));
    // Unchanged context lines are escaped on both sides too.
    const context = rules.renderRulesDiff(rules.diffRuleLines('<svg onload=x>\nold', '<svg onload=x>\nnew'));
    assert.equal(context.includes('<svg'), false, 'unchanged lines must not render as markup');
    assert.equal(context.split('&lt;svg onload=x&gt;').length - 1, 2);

    // Long unchanged runs collapse around the changes.
    const long = Array.from({ length: 40 }, (_, i) => `line ${i}`);
    const changed = [...long]; changed[20] = 'line twenty';
    const collapsed = rules.renderRulesDiff(rules.diffRuleLines(long.join('\n'), changed.join('\n')));
    assert.ok(collapsed.includes('17 unchanged lines'));
    assert.ok(collapsed.includes('16 unchanged lines'));
    assert.ok(collapsed.includes('line twenty'));

    // Oversized middle regions fall back to removed-then-added, counts exact.
    const big = Array.from({ length: 2100 }, (_, i) => `old ${i}`).join('\n');
    const bigNew = Array.from({ length: 2100 }, (_, i) => `new ${i}`).join('\n');
    const fallback = rules.diffRuleLines(big, bigNew);
    assert.equal(fallback.simplified, true);
    assert.equal(fallback.added, 2100);
    assert.equal(fallback.removed, 2100);
    assert.ok(rules.renderRulesDiff(fallback).includes('too large to align line by line'));

    assert.ok(rules.renderRulesDiff(same).includes('No changes'));
}

// ── Save flows ──
const BASE = '# Rules\n- keep decisions\n';
const DRAFT = '# Rules\n- keep decisions\n- <b>tag</b> agents\n';

function freshView() {
    const view = {
        ctx: { epoch: 7, sessionGeneration: 1, identity: { permissions: ['read', 'write', 'manage'] } },
        spaceId: 'demo', tab: 'rules', info: {}, rulesData: { status: 'ok', rules: BASE },
    };
    rules.setCurrentView(view);
    return view;
}

function openWithDraft(view, draft = DRAFT) {
    calls.length = 0; toasts.length = 0;
    rules.openRulesEditor(view);
    assert.equal(modal.title, 'Review rule changes');
    assert.equal(modal.label, 'Review changes');
    assert.ok(modal.body.includes('Create a backup of <strong>demo</strong> before saving'));
    assert.ok(modal.body.includes('Replaces all rules.'));
    assert.ok(modal.body.includes('the last save wins'));
    elements.get('sdRulesInput').value = draft;
    return rules.active();
}

const status = () => elements.get('sdRulesStatus').innerHTML;
const flush = () => { while (timers.length) timers.shift()(); };

// 1. Edit → Review switches to Changes without any request.
{
    const view = freshView();
    const editor = openWithDraft(view);
    assert.equal(await modal.onConfirm(), false);
    assert.equal(editor.mode, 'changes');
    assert.deepEqual(calls, []);
    flush();
    assert.equal(elements.get('modalConfirmBtn').textContent, 'Back up & save rules');
    assert.ok(elements.get('sdRulesCounts').innerHTML.includes('+1'));
    assert.ok(elements.get('sdRulesCounts').innerHTML.includes('−0'));
    assert.ok(elements.get('sdRulesChanges').innerHTML.includes('&lt;b&gt;tag&lt;/b&gt; agents'));
    assert.equal(elements.get('sdRulesInput').hidden, true);
    rules.setRulesEditorMode(view, editor, 'preview');
    assert.ok(elements.get('sdRulesPreview').innerHTML.startsWith('<md>'));
    assert.equal(elements.get('sdRulesPreview').hidden, false);
}

// 2. Happy path: re-read, backup, re-read, save — in that order.
{
    const view = freshView();
    const editor = openWithDraft(view);
    await modal.onConfirm();
    script = {
        space_rules: [{ status: 'ok', rules: BASE }, { status: 'ok', rules: BASE }, { status: 'ok', rules: DRAFT }],
        backup_create: [{ status: 'created', backup_id: 'demo/2026-10-11T10-00-00', files_count: 4 }],
        space_update_rules: [{ status: 'ok', space_id: 'demo', rules_size: 44 }],
    };
    const outcome = await modal.onConfirm();
    assert.equal(outcome, true);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create', 'space_rules', 'space_update_rules', 'space_rules']);
    assert.deepEqual(plain(calls[1].args), { space_id: 'demo', description: 'Before rules update' });
    assert.deepEqual(plain(calls[3].args), { space_id: 'demo', rules: DRAFT });
    assert.equal(toasts.at(-1).kind, 'ok');
    assert.ok(toasts.at(-1).message.includes('44 B'));
    assert.ok(toasts.at(-1).message.includes('demo/2026-10-11T10-00-00'));
    assert.equal(editor.saving, false);
}

// 3. Explicit opt-out: no backup request at all.
{
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    rules.active().backup = false;
    script = { space_rules: [{ status: 'ok', rules: BASE }, { status: 'ok', rules: DRAFT }], space_update_rules: [{ status: 'ok', rules_size: 44 }] };
    assert.equal(await modal.onConfirm(), true);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'space_update_rules', 'space_rules']);
    assert.ok(toasts.at(-1).message.includes('No backup was created.'));
}

// 4. Backup failure (error status, unexpected status) never saves.
for (const failure of [
    { status: 'error', message: 'Storage <unavailable>' },
    { status: 'ok', backup_id: 'not-a-created-status' },
]) {
    const view = freshView();
    const editor = openWithDraft(view);
    await modal.onConfirm();
    script = { space_rules: [{ status: 'ok', rules: BASE }], backup_create: [failure] };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create']);
    assert.ok(status().includes('Backup failed'));
    assert.ok(status().includes('The rules were not saved.'));
    if (failure.message) assert.ok(status().includes('Storage &lt;unavailable&gt;'));
    assert.equal(editor.draft, DRAFT, 'the draft is kept');
    assert.deepEqual(toasts, []);
}

// 4b. An unconfirmed backup (thrown, unreadable) never saves and is not called failed.
for (const failure of [() => { throw new Error('network'); }, { status: 'error', transport_unconfirmed: true, message: 'Empty response' }]) {
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    script = { space_rules: [{ status: 'ok', rules: BASE }], backup_create: [failure] };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create']);
    assert.ok(status().includes('Backup not confirmed'));
    assert.ok(status().includes('A backup may exist in Backups. The rules were not saved.'));
    assert.equal(status().includes('Backup failed'), false);
}

// 5. Permission denial on backup and on save: verbatim, modal stays open.
{
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    script = { space_rules: [{ status: 'ok', rules: BASE }], backup_create: [{ status: 'error', message: "The 'write' permission is required for this operation" }] };
    assert.equal(await modal.onConfirm(), false);
    assert.ok(status().includes('permission is required'));
    assert.equal(calls.some(call => call.tool === 'space_update_rules'), false);

    script = {
        space_rules: [{ status: 'ok', rules: BASE }, { status: 'ok', rules: BASE }, { status: 'ok', rules: BASE }, { status: 'ok', rules: BASE }],
        backup_create: [{ status: 'created', backup_id: 'demo/b2' }],
        space_update_rules: [{ status: 'error', message: "The 'manage' permission is required for this operation" }],
    };
    calls.length = 0;
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool).slice(0, 5), ['space_rules', 'backup_create', 'space_rules', 'space_update_rules', 'space_rules']);
    assert.ok(status().includes('The rules were not saved'));
    assert.ok(status().includes('Backup demo/b2 was created. The stored rules are unchanged.'));
    assert.ok(status().includes('manage'));
    assert.deepEqual(toasts, []);
}

// 5b. An unconfirmed or refused save is reconciled by reading the stored rules.
for (const [outcome, stored, expected, base] of [
    [() => { throw new Error('network'); }, { status: 'ok', rules: DRAFT }, 'the stored rules now match your draft', DRAFT],
    [{ status: 'error', transport_unconfirmed: true, message: 'Empty response' }, { status: 'ok', rules: DRAFT }, 'the stored rules now match your draft', DRAFT],
    [{ status: 'error', transport_unconfirmed: true, message: 'Invalid JSON' }, { status: 'ok', rules: BASE }, 'The stored rules are unchanged.', BASE],
    [() => { throw new Error('network'); }, { status: 'error', message: 'down' }, 'Save outcome unknown', BASE],
    [{ status: 'error', message: 'refused' }, { status: 'ok', rules: '# Someone else\n' }, 'changed, but not to your draft', '# Someone else\n'],
]) {
    const view = freshView();
    const editor = openWithDraft(view);
    await modal.onConfirm();
    editor.backup = false;
    script = {
        space_rules: [{ status: 'ok', rules: BASE }, stored, { status: 'ok', rules: stored.rules ?? BASE }],
        space_update_rules: [outcome],
    };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool).slice(0, 3), ['space_rules', 'space_update_rules', 'space_rules']);
    assert.ok(status().includes(expected), expected);
    assert.equal(editor.base, base);
    if (expected !== 'The stored rules are unchanged.') assert.equal(status().includes('unchanged'), false);
    assert.deepEqual(toasts, []);
}

// 6. Rules changed before the backup: no backup, no save, new diff to reconfirm.
{
    const view = freshView();
    const editor = openWithDraft(view);
    await modal.onConfirm();
    const OTHER = '# Rules\n- keep decisions\n- someone else\n';
    script = { space_rules: [{ status: 'ok', rules: OTHER }] };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules']);
    assert.equal(editor.base, OTHER);
    assert.equal(editor.mode, 'changes');
    assert.ok(status().includes('changed after you opened the editor'));
    assert.ok(elements.get('sdRulesChanges').innerHTML.includes('someone else'));

    // Reconfirming the new diff saves against the new base.
    script = {
        space_rules: [{ status: 'ok', rules: OTHER }, { status: 'ok', rules: OTHER }, { status: 'ok', rules: DRAFT }],
        backup_create: [{ status: 'created', backup_id: 'demo/b3' }],
        space_update_rules: [{ status: 'ok', rules_size: 44 }],
    };
    calls.length = 0;
    assert.equal(await modal.onConfirm(), true);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create', 'space_rules', 'space_update_rules', 'space_rules']);
}

// 7. Rules changed between the backup and the save: reported, not saved.
{
    const view = freshView();
    const editor = openWithDraft(view);
    await modal.onConfirm();
    script = {
        space_rules: [{ status: 'ok', rules: BASE }, { status: 'ok', rules: `${BASE}- late edit\n` }],
        backup_create: [{ status: 'created', backup_id: 'demo/b4' }],
    };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create', 'space_rules']);
    assert.ok(status().includes('Backup demo/b4 was already created.'));
    assert.equal(editor.base, `${BASE}- late edit\n`);
}

// 8. Re-read failure stops before any backup or save.
{
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    script = { space_rules: [{ status: 'error', message: 'Access denied' }] };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules']);
    assert.ok(status().includes('Could not re-read the current rules'));
    assert.ok(status().includes('No backup was created and the rules were not saved.'));
}

// 9. Local refusals: no change, empty, oversize — no requests.
for (const [draft, message] of [[BASE, 'No changes to save'], ['   \n', 'Rules cannot be empty'], ['x'.repeat(50001), '50,000-character limit']]) {
    const view = freshView();
    openWithDraft(view, draft);
    await modal.onConfirm();
    script = {};
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls, []);
    assert.ok(status().includes(message), message);
}

// 10. Navigation during the backup drops the continuation: no save.
{
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    script = {
        space_rules: [{ status: 'ok', rules: BASE }],
        backup_create: [() => { context.AdminRouter.epoch = 8; return { status: 'created', backup_id: 'demo/b5' }; }],
    };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules', 'backup_create']);
    context.AdminRouter.epoch = 7;
}

// 11. Closing the modal during the re-read drops the continuation.
{
    const view = freshView();
    openWithDraft(view);
    await modal.onConfirm();
    script = { space_rules: [() => { elements.get('adminModal').style.display = 'none'; return { status: 'ok', rules: BASE }; }] };
    assert.equal(await modal.onConfirm(), false);
    assert.deepEqual(calls.map(call => call.tool), ['space_rules']);
}

// 12. Without manage permission the editor never opens.
{
    const view = freshView();
    view.ctx.identity.permissions = ['read', 'write'];
    modal = null;
    rules.openRulesEditor(view);
    assert.equal(modal, null);
}

console.log('admin space rules review runtime: ok');
