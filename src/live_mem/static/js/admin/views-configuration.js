/* #1390: one controller for React DS and the existing legacy entry.
 * Reads/writes use callTool and the host's route/session generation. No poll,
 * provider probe, implicit save, localStorage draft or global configuration write.
 */
(() => {
    const surface = HivemindLegacyHost.configurationView;
    let state, mount, flight = 0;
    const ok = data => data && ['ok', 'partial'].includes(data.status);
    const message = data => data && (data.message || data.reason) || 'Request unavailable. Refresh before retrying.';
    const text = value => value === null || value === undefined ? 'Unset' : typeof value === 'object' ? JSON.stringify(value) : String(value);
    const typeLabel = row => row.value_type.includes('bool') ? 'true or false'
        : row.value_type.includes('int') ? 'Whole number' : row.value_type.includes('float') ? 'Number'
        : /list|tuple/.test(row.value_type) ? 'JSON list' : 'Text';
    const current = () => !!mount && mount.isCurrent();
    const entries = () => (state.data?.sections || []).flatMap(section => section.entries || []);
    function publish() {
        if (!current()) return;
        const view = { ...state, mount: state.target, entries: entries(), text, typeLabel,
            onRefresh: load, onScope: selectScope, onSearch: search, onGroup: group, onEdit: edit, onUndo: undo, onReset: reset, onDiscard: discard, onPreview: preview, onCopy: copy, onSave: save,
            onMode: mode, onThreshold: threshold };
        if (surface.external()) surface.publish(view);
        else fallback(view);
    }
    function search(value) { if (current()) { state.query = value; publish(); } }
    function group(value) { if (current()) { state.group = value; publish(); } }
    function discard() { if (current()) { state.edits = {}; state.preview = null; state.notice = ''; publish(); } }
    function undo(key) { if (current() && !state.busy) { const next = { ...state.edits }; delete next[key]; state.edits = next; state.preview = null; state.notice = ''; publish(); } }
    function edit(key, value) { if (value === '') return undo(key); if (current() && !state.busy) { state.edits = { ...state.edits, [key]: value }; state.preview = null; state.notice = ''; publish(); } }
    function reset(key) { edit(key, null); }
    function mode(value) { if (current() && !state.busy) { state.inherit = value === 'inherit'; state.notice = ''; publish(); } }
    function threshold(value) { if (current() && !state.busy) { state.threshold = value; state.notice = ''; publish(); } }
    async function load() {
        if (!current() || state.busy) return;
        const owner = mount, request = ++flight;
        state.busy = true; state.data = null; state.diagnostics = null; state.space = null; state.edits = {}; state.preview = null; state.notice = ''; publish();
        try {
            if (state.scope === 'global') {
                // #2118: administrator service diagnostics (formerly on the Operations page). The
                // server returns the instance section to administrators only; it is never asked otherwise.
                const diagnostics = state.admin ? callTool('space_activity_summary', { window: '24h' }).catch(() => null) : Promise.resolve(undefined);
                const [data, spaces, summary] = await Promise.all([callTool('admin_configuration', {}), callTool('space_list', { include_counts: false }), diagnostics]);
                if (owner !== mount || !current() || request !== flight) return;
                state.data = data;
                state.diagnostics = summary === undefined ? null : ok(summary)
                    ? { service: summary.service ?? null } : { error: message(summary) };
                state.spaces = spaces?.status === 'ok' ? spaces.spaces || [] : [];
                state.spaceError = spaces?.status === 'ok' ? '' : message(spaces);
            } else {
                const data = await callTool('space_info', { space_id: state.scope.slice(6) });
                if (owner !== mount || !current() || request !== flight) return;
                state.space = data?.status === 'ok' ? data.automatic_consolidation : null;
                state.canManage = Array.isArray(data?.session_actions) ? ['manage', 'read', 'write'].every(a => data.session_actions.includes(a)) : true;
                state.notice = state.space ? '' : message(data);
                state.inherit = state.space?.source === 'instance';
                state.threshold = String(state.space?.threshold ?? '');
            }
        } catch (_) {
            if (owner !== mount || !current() || request !== flight) return;
            state.notice = 'Request failed. Refresh before retrying.';
        } finally {
            if (owner === mount && current() && request === flight) { state.busy = false; publish(); }
        }
    }
    function selectScope(value) {
        if (!current() || state.busy || value === state.scope) return;
        state.scope = value; state.query = ''; state.group = ''; load();
    }
    async function preview() {
        if (!current() || state.busy) return;
        const changes = {};
        try {
            for (const [key, raw] of Object.entries(state.edits)) {
                const row = entries().find(entry => entry.key === key && entry.editable);
                if (!row) throw new Error();
                if (raw === null) changes[key] = null;
                else if (row.value_type.includes('bool')) {
                    if (!['true', 'false'].includes(raw)) throw new Error();
                    changes[key] = raw === 'true';
                } else if (/int|float|list|tuple/.test(row.value_type)) {
                    changes[key] = JSON.parse(raw);
                } else changes[key] = raw;
            }
        } catch (_) { state.notice = 'Invalid draft value. Use a number, true/false or a JSON list as indicated.'; publish(); return; }
        const owner = mount, request = ++flight;
        state.busy = true; state.preview = null; state.notice = ''; publish();
        try {
            const data = await callTool('admin_configuration', { changes });
            if (owner !== mount || !current() || request !== flight) return;
            if (ok(data) && data.draft) state.preview = data.draft;
            else state.notice = message(data);
        } catch (_) { if (owner === mount && current()) state.notice = 'Preview failed; active settings are unchanged.'; }
        finally { if (owner === mount && current() && request === flight) { state.busy = false; publish(); } }
    }
    async function copy() {
        if (!current() || state.busy || !state.preview) return;
        const owner = mount, value = state.preview.env;
        try {
            await navigator.clipboard.writeText(value);
            if (owner === mount && current()) { state.notice = 'Changed assignments copied. Nothing was applied.'; publish(); }
        } catch (_) { if (owner === mount && current()) { state.notice = 'Clipboard unavailable. Select the preview text and copy it manually.'; publish(); } }
    }
    async function save() {
        if (!current() || state.busy || state.canManage === false || !state.space || !['instance','space'].includes(state.space.source)) return;
        const value = state.inherit ? 'default' : Number(state.threshold);
        if (!state.inherit && (!/^\d+$/.test(state.threshold) || !Number.isSafeInteger(value))) {
            state.notice = 'Use a non-negative integer; 0 explicitly disables automatic consolidation.'; publish(); return;
        }
        const owner = mount, spaceId = state.scope.slice(6), request = ++flight;
        const expected = { source: state.space.source, threshold: state.space.threshold, space_created_at: state.space.space_created_at };
        if (Object.hasOwn(state.space, 'authorization_id')) expected.authorization_id = state.space.authorization_id;
        state.busy = true; state.notice = ''; publish();
        try {
            const result = await callTool('space_auto_consolidation', { space_id: spaceId, threshold: value, expected });
            if (owner !== mount || !current() || request !== flight) return;
            if (result?.status !== 'ok') {
                state.space = null;
                state.notice = result?.reason === 'policy_conflict' ? 'Conflict: this policy changed. Refresh before editing again.' : message(result);
                return;
            }
            const info = await callTool('space_info', { space_id: spaceId });
            if (owner !== mount || !current() || request !== flight) return;
            const policy = info?.status === 'ok' && info.automatic_consolidation;
            if (!policy || policy.source !== result.source || policy.threshold !== result.threshold
                    || policy.space_created_at !== expected.space_created_at
                    || Object.hasOwn(result, 'authorization_id') && result.authorization_id !== policy.authorization_id) {
                state.space = null;
                state.notice = 'Save outcome could not be verified. Refresh before retrying.';
                return;
            }
            state.space = policy; state.inherit = policy.source === 'instance'; state.threshold = String(policy.threshold);
            state.notice = 'Space override saved and verified.';
        } catch (_) {
            if (owner === mount && current()) { state.space = null; state.notice = 'Save outcome unknown. Refresh before retrying.'; }
        } finally { if (owner === mount && current() && request === flight) { state.busy = false; publish(); } }
    }
    function fallback(view) {
        const expanded = new Set([...view.mount.querySelectorAll('details[open]')].map(el => el.dataset.configEntry));
        const options = [{space_id:null}, ...view.spaces].map(space => `<option value="${esc(space.space_id === null ? 'global' : 'space:' + space.space_id)}" ${(space.space_id === null ? 'global' : 'space:' + space.space_id) === view.scope ? 'selected' : ''}>${esc(space.space_id === null ? 'Global' : space.space_id)}</option>`).join('');
        const rows = view.entries.filter(row => !view.query || `${row.key} ${row.label} ${row.group}`.toLowerCase().includes(view.query.toLowerCase()));
        view.mount.innerHTML = `<div class="page-header"><h1>Configuration</h1><button class="btn btn-secondary" data-config="refresh" ${view.busy ? 'disabled' : ''}>Refresh</button></div>
            <p>Effective process settings. Global drafts never apply changes. Secrets show presence only.</p>
            <label>Scope <select aria-label="Scope" data-config="scope" ${view.busy ? 'disabled' : ''}>${options}</select></label>
            ${view.notice ? `<p role="status">${esc(view.notice)}</p>` : ''}
            ${view.busy && !view.data && !view.space ? stateLoading('Loading configuration…') : view.scope === 'global' ? `
                ${!ok(view.data) ? stateError({title:'Configuration unavailable',message:message(view.data)}) : ''}
                ${ok(view.data) && Array.isArray(view.data.missing_settings) && view.data.missing_settings.length ? `<details><summary>Required configuration missing</summary>${view.data.missing_settings.map(alert => `<p><code>${esc(alert.key)}</code> · ${esc(alert.service)}. ${esc(alert.impact)} ${esc(alert.action)}</p>`).join('')}</details>` : ''}
                ${(view.data?.sections || []).filter(section => section.status !== 'ok').map(section => `<p>${esc(section.service)}: ${esc(section.status)} · ${esc(section.message || 'Effective values unavailable; no defaults substituted.')}</p>`).join('')}
                ${(view.data?.sections || []).filter(section => section.service === 'upstream').map(section => `<details><summary>Upstream observations · ${esc(section.status)}</summary><pre>${esc(JSON.stringify({observed_at:section.observed_at,hops:section.hops || []},null,2))}</pre></details>`).join('')}
                <label>Search <input data-config="search" value="${esc(view.query)}"></label>
                ${rows.map(row => `<details data-config-entry="${esc(row.service + ':' + row.key)}" ${expanded.has(row.service + ':' + row.key) ? 'open' : ''}><summary>${esc(row.label)} · ${esc(row.secret ? row.presence === undefined ? 'Not observed' : row.presence ? 'Configured' : 'Not configured' : row.state === 'not_observed' ? 'Not observed' : row.state === 'inactive' ? 'Inactive setting' : text(row.value))} ${esc(row.unit)}</summary>
                    <p><code>${esc(row.key)}</code> · ${esc(row.service)} · ${esc(row.kind)} · ${esc(row.source)}</p><p>${esc(row.help)}</p>
                    <p>Default: ${esc(row.default_known ? text(row.default) : 'Not declared')}</p>
                    ${row.editable ? `<label>Draft (${esc(typeLabel(row))}) <input data-config="edit" data-key="${esc(row.key)}" value="${esc(Object.hasOwn(view.edits,row.key) && view.edits[row.key] !== null ? text(view.edits[row.key]) : '')}" placeholder="Enter a new value"></label>${Object.hasOwn(view.edits,row.key) ? `<button data-config="undo" data-key="${esc(row.key)}">Undo change</button>` : ''}${row.default_known ? `<button data-config="reset" data-key="${esc(row.key)}">Remove override from .env</button>` : ''}` : '<p>Read only</p>'}</details>`).join('')}
                <p>${esc(String(Object.keys(view.edits).length))} pending changes</p><button data-config="preview" ${view.busy || !Object.keys(view.edits).length ? 'disabled' : ''}>Validate .env preview</button><button data-config="discard" ${view.busy || !Object.keys(view.edits).length ? 'disabled' : ''}>Discard draft</button>
                ${view.preview ? `<p>${esc(view.preview.message)}</p><pre tabindex="0">${esc(view.preview.env)}</pre><p>Remove keys: ${esc(view.preview.removals.join(', ') || 'None')}</p><button data-config="copy">Copy .env changes</button>` : ''}` : `
                <h2>Automatic consolidation</h2><p>Global default: ${esc(text(view.space?.global_threshold))} · Space override: ${esc(view.space?.source === 'space' ? text(view.space.threshold) : 'Inherited')} · Effective: ${esc(text(view.space?.threshold))}</p>
                <label>Policy <select aria-label="Policy" data-config="mode"><option value="inherit" ${view.inherit ? 'selected' : ''}>Inherit global</option><option value="override" ${!view.inherit ? 'selected' : ''}>Set override</option></select></label>
                <label>Eligible notes <input aria-label="Eligible notes" data-config="threshold" value="${esc(view.threshold)}" ${view.inherit ? 'disabled' : ''}></label><p>0 disables admission. No note-count limit on a normal run.</p>
                <button data-config="save" ${view.busy || !view.space?.source ? 'disabled' : ''}>Save overrides</button>`}`;
    }
    AdminViews.register('configuration', (container, params, ctx) => {
        mount = ctx.mount;
        const owner = mount;
        container.innerHTML = '<div id="configurationPage"></div>';
        state = { target: container.firstElementChild, scope:'global', query:'', group:'', spaces:[],
            data:null, diagnostics:null, admin:!!(ctx.identity?.client_name && Array.isArray(ctx.identity.permissions) && ctx.identity.permissions.includes('admin')),
            space:null, busy:false, edits:{}, preview:null, notice:'', spaceError:'', inherit:true, threshold:'' };
        mount.signal?.addEventListener('abort', () => {
            if (mount === owner) { ++flight; mount = null; state = null; surface.publish({mount:null}); }
        }, {once:true});
        mount.listen(container, 'change', event => {
            const el = event.target, action = el.dataset.config;
            if (action === 'scope') selectScope(el.value);
            if (action === 'search') search(el.value);
            if (action === 'edit') edit(el.dataset.key, el.value);
            if (action === 'mode') mode(el.value);
            if (action === 'threshold') threshold(el.value);
        });
        mount.listen(container, 'click', event => {
            const el = event.target.closest('[data-config]');
            if (!el || !current()) return;
            const actions = {refresh:load, preview, discard, copy, save, reset:() => reset(el.dataset.key), undo:() => undo(el.dataset.key)};
            actions[el.dataset.config]?.();
        });
        load();
    });
})();
