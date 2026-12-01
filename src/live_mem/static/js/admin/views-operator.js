/**
 * Operator tools view (P8-4, issue #142) — routes #/operator/backups and
 * #/operator/maintenance, both dispatched here via params.tab.
 *
 * Backups (§4.6 B1–B5, §5.8.1): global inventory, single- and all-spaces
 * backup create, typed-confirmation restore/delete. A Space context restricts
 * listing and creation to its target and removes the all-spaces action.
 * Maintenance (#1874) runs in each space's Settings; the global route only
 * publishes the container of the React choose-space entry. Compact, repair,
 * retained-note restore and orphan-note collection are owned there.
 *
 * Real data only; no polling (D8). Escaping per §7.3.3 R1–R6: every dynamic
 * value through esc() at the sink; server text only via serverMessage();
 * all actions via the shell [data-action] delegate (CSP-safe). Permission gates
 * read the cached identity (never a fresh probe); the server stays authoritative.
 *
 * Timestamp note: the shared formatter recognizes the compact UTC forms used
 * by backup_list.timestamp and admin_gc_notes `oldest`, then presents them in
 * the browser's local time like the ISO-8601 fields.
 */
(function () {
    'use strict';

    const state = {
        identity: {},
        tab: 'backups',
        spaceId: '',        // optional Portal Space context; never stored
        spaces: null,       // last space_list payload (pickers)
        sessionGeneration: null,
    };

    function perms() {
        return (state.identity && Array.isArray(state.identity.permissions)) ? state.identity.permissions : [];
    }
    function isAdmin() {
        // Runtime harnesses can execute this view without the full shell. The
        // shipped page loads the generated mapping first; the fallback keeps
        // this standalone module defensive and is still only a UI hint.
        if (typeof toolCapabilityHint === 'function') {
            return toolCapabilityHint('admin_gc_notes', state.identity).available;
        }
        return perms().includes('admin');
    }
    // Render a required numeric metric: a real number (incl. 0) shows as-is; an
    // ABSENT field shows "—" — never a fabricated 0.
    function numOr(v, dash) { return (typeof v === 'number') ? String(v) : (dash || '—'); }

    // Modal-instance token (see views-consolidation.js): a slow/out-of-order
    // continuation drops instead of closing or overwriting a NEWER same-route
    // modal. Checked with the navigation epoch before any modal/close effect.
    let _modalOp = 0;
    function beginModalOp() { return ++_modalOp; }
    function modalOpCurrent(t) { return _modalOp === t; }

    // Session-ownership boundary (§3.1.4): logout / 401 wipes the shell but does
    // not bump the route epoch, so a continuation must ALSO verify the session is
    // still active before any effect or further request. `livemem_auth` is
    // HttpOnly; we read the shell's login-overlay visibility as the signal.
    function sessionActive() {
        const ov = document.getElementById('loginOverlay');
        return !ov || ov.classList.contains('hidden');
    }

    // ───────────────────────── render entry ─────────────────────────

    function render(contentEl, params, ctx) {
        const nextSessionGeneration = (ctx && Number.isInteger(ctx.sessionGeneration))
            ? ctx.sessionGeneration
            : null;
        if (state.sessionGeneration !== nextSessionGeneration) {
            // View-module state survives a shell wipe; never carry it into another session.
            state.spaces = null;
            _modalOp += 1;
        }
        state.sessionGeneration = nextSessionGeneration;
        state.identity = (ctx && ctx.identity) || {};
        const scopedId = params && params.spaceId;
        state.spaceId = typeof scopedId === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(scopedId) ? scopedId : '';
        if (scopedId !== undefined && !state.spaceId) {
            contentEl.innerHTML = stateUnavailable('Invalid space identifier.');
            return;
        }
        state.tab = (params && params.tab) === 'maintenance' ? 'maintenance' : 'backups';
        const epoch = ctx ? ctx.epoch : AdminRouter.epoch;
        if (state.tab === 'maintenance') {
            contentEl.innerHTML = '<div id="maintenanceEntry"></div>';
            if (typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.maintenanceView?.external()) {
                const mount = ctx.mount;
                HivemindLegacyHost.maintenanceView.publish({ mount: contentEl.firstElementChild, owner: mount, identity: state.identity, epoch });
                mount.signal?.addEventListener('abort', () => HivemindLegacyHost.maintenanceView.publish({ mount: null }), { once: true });
            } else contentEl.innerHTML = stateUnavailable('Maintenance runs in each space: open a space, then Settings.');
        } else if (typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.backupsView?.external()) {
            contentEl.innerHTML = '<div id="backupsPage"></div>';
            const mount = ctx.mount;
            HivemindLegacyHost.backupsView.publish({mount:contentEl.firstElementChild,
                owner:mount, identity:state.identity, spaceId:state.spaceId, epoch});
            mount.signal?.addEventListener('abort', () => HivemindLegacyHost.backupsView.publish({mount:null}), {once:true});
        } else renderBackups(contentEl, epoch);
    }

    function refreshBtn(action) {
        return `<button type="button" class="btn btn-secondary btn-sm" data-action="${esc(action)}">${icon('refresh')}<span>Refresh</span></button>`;
    }

    // Shared space picker (options from cached space_list). §5.8.1: space_list
    // error → the picker is disabled with an explicit error state.
    function spacePicker(id) {
        const sp = state.spaces;
        if (!sp || sp.status !== 'ok') {
            const msg = sp && sp.message ? serverMessage(sp.message) : '';
            return `<div class="form-group"><label class="form-label" for="${esc(id)}">Space</label>
                <select class="form-input" id="${esc(id)}" disabled><option>— spaces unavailable —</option></select>
                <p class="form-error">${icon('alert')} Couldn't load spaces.</p>${msg}</div>`;
        }
        const spaces = Array.isArray(sp.spaces) ? sp.spaces : [];
        const opts = ['<option value="">— select a space —</option>']
            .concat(spaces.map(s => `<option value="${esc(String(s.space_id))}">${esc(String(s.space_id))}</option>`))
            .join('');
        return `<div class="form-group"><label class="form-label" for="${esc(id)}">Space</label>
            <select class="form-input mono" id="${esc(id)}">${opts}</select></div>`;
    }

    // ═════════════════════════ BACKUPS TAB (§5.8.1) ═════════════════════════

    function renderBackups(contentEl, epoch) {
        contentEl.innerHTML = `<div class="page">
            ${pageHeader('Backups', refreshBtn('op-backups-refresh'))}
            <div id="opBackupsActions" class="op-actions-bar"></div>
            <div id="opBackupsList">${panel(stateLoading('Loading backups…'))}</div>
        </div>`;
        loadBackups(epoch);
    }

    async function loadBackups(epoch) {
        const spaceId = state.spaceId;
        const generation = state.sessionGeneration;
        const isCurrent = () => AdminRouter.epoch === epoch && state.tab === 'backups'
            && state.spaceId === spaceId && state.sessionGeneration === generation
            && sessionGenerationIsCurrent(generation) && sessionActive();
        let backups, spaces;
        try {
            if (spaceId) {
                backups = await callTool('backup_list', { space_id: spaceId });
                spaces = { status: 'ok', spaces: [{ space_id: spaceId }] };
            } else {
                [backups, spaces] = await Promise.all([
                    callTool('backup_list', {}),
                    callTool('space_list', { include_counts: false }),
                ]);
            }
        } catch (e) {
            if (!isCurrent()) return;
            paintBackupsList({ status: 'error' });
            return;
        }
        if (!isCurrent()) return;
        state.spaces = spaces;
        paintBackupsActions();
        paintBackupsList(backups);
    }

    function paintBackupsActions() {
        const el = document.getElementById('opBackupsActions');
        if (!el) return;
        const createBtn = `<button type="button" class="btn btn-primary btn-sm" data-action="op-backup-create">${icon('plus')}<span>New backup</span></button>`;
        // All-spaces backup is admin-only server-side (empty space_id); hide it
        // otherwise (§5.8.1) rather than showing an action that will 403.
        const allBtn = isAdmin() && !state.spaceId
            ? `<button type="button" class="btn btn-secondary btn-sm" data-action="op-backup-all">${icon('backups')}<span>Back up all spaces</span></button>`
            : '';
        el.innerHTML = createBtn + ' ' + allBtn;
    }

    function paintBackupsList(data) {
        const el = document.getElementById('opBackupsList');
        if (!el) return;
        if (!data || data.status !== 'ok') {
            // §5.0 sentinels are not retryable — dedicated NOT-AVAILABLE state.
            if (data && (data.status === 'truncated' || data.status === 'rate_limited' || data.status === 'read_only')) {
                el.innerHTML = panel(stateUnavailable(data.message));
                return;
            }
            el.innerHTML = panel(stateError({ title: "Couldn't load backups", message: data && data.message, retryAction: 'op-backups-refresh' }));
            return;
        }
        const backups = (Array.isArray(data.backups) ? data.backups : [])
            .filter(backup => !state.spaceId || backup.space_id === state.spaceId);
        const filteredBanner = data.filtered_by_token === true
            ? `<div class="op-filtered-banner state-degraded" role="status">${icon('alert')}<span>List filtered to your token's space allowlist.</span></div>`
            : '';
        let body;
        if (!backups.length) {
            body = stateEmpty({ title: 'No backups', hint: 'No backup archives are visible to this token.' });
        } else {
            const rows = backups.map(backupRow).join('');
            const table = dataTable(['Backup', 'Space', 'Timestamp (local)', 'Files', 'Size', 'Actions'], rows);
            body = `<div class="panel-header"><h2>Backups</h2><span class="count-pill mono">${esc(String(state.spaceId ? backups.length : (data.total ?? backups.length)))}</span></div>${table}`;
        }
        el.innerHTML = filteredBanner + panel(body);
    }

    function backupRow(b) {
        const bid = String(b.backup_id || '');
        const sid = String(b.space_id || '');
        const ts = b.timestamp ? renderTimestamp(b.timestamp) : '<span class="text-faint">—</span>';
        const files = (typeof b.files_count === 'number') ? String(b.files_count) : '—';
        const size = (typeof b.total_size === 'number') ? fmtSize(b.total_size) : '—';
        const desc = b.description ? `<div class="op-backup-desc body-small">${esc(String(b.description))}</div>` : '';
        const restoreBtn = `<button type="button" class="btn btn-secondary btn-sm" data-action="op-backup-restore" data-backup-id="${esc(bid)}" data-space="${esc(sid)}" aria-label="Restore backup ${esc(bid)}">${icon('restore')}<span>Restore</span></button>`;
        const deleteBtn = `<button type="button" class="btn btn-danger btn-sm" data-action="op-backup-delete" data-backup-id="${esc(bid)}" aria-label="Delete backup ${esc(bid)}">${icon('trash')}<span>Delete</span></button>`;
        return `<tr>
            <td>${copyable(bid, truncateMiddle(bid, 12, 8))}${desc}</td>
            <td><a class="mono" href="#/spaces/${esc(encodeURIComponent(sid))}">${esc(sid)}</a></td>
            <td>${ts}</td>
            <td class="num mono">${esc(files)}</td>
            <td class="num mono">${esc(size)}</td>
            <td class="actions">${restoreBtn} ${deleteBtn}</td>
        </tr>`;
    }

    // ── create single backup ──
    function openCreateBackup() {
        const spaceId = state.spaceId;
        const body = `${spacePicker('opBackupCreateSpace')}
            <div class="form-group">
                <label class="form-label" for="opBackupCreateDesc">Description (optional)</label>
                <input class="form-input" id="opBackupCreateDesc" maxlength="500" autocomplete="off">
            </div>
            <div id="opBackupCreateErr"></div>`;
        const epoch = AdminRouter.epoch;
        const op = beginModalOp();
        showModal('New backup', body, 'Create backup', async () => {
            if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
            const sel = document.getElementById('opBackupCreateSpace');
            const sid = spaceId || (sel ? sel.value : '');
            const errEl = document.getElementById('opBackupCreateErr');
            if (!sid) { if (errEl) errEl.innerHTML = `<p class="form-error">${icon('alert')} Select a space.</p>`; return false; }
            const descEl = document.getElementById('opBackupCreateDesc');
            const desc = descEl ? descEl.value : '';
            const args = { space_id: sid };
            if (desc) args.description = desc;
            let data;
            try { data = await callTool('backup_create', args); }
            catch (e) { if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false; if (errEl) errEl.innerHTML = `<p class="form-error">Request failed.</p>`; return false; }
            // Drop if navigated away OR a newer modal replaced this one — an old
            // success returning true would closeModal() the newer confirmation.
            if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
            if (data && data.status === 'created') {
                showToast('ok', 'Backup created');
                loadBackups(epoch);
                return true;
            }
            if (errEl) errEl.innerHTML = serverMessage(data && data.message) || `<p class="form-error">The server refused or failed this operation.</p>`;
            return false;
        });
        const picker = document.getElementById('opBackupCreateSpace');
        if (spaceId && picker) { picker.value = spaceId; picker.disabled = true; }
    }

    // ── all-spaces backup (admin) ──
    function backupAll() {
        if (state.spaceId) return;
        const epoch = AdminRouter.epoch;
        const op = beginModalOp();
        showModal('Back up all spaces',
            `<p class="body-small">Creates a backup for every space you can see (admin). This may take a while and runs server-side.</p>
            <div class="form-group">
                <label class="form-label" for="opBackupAllDesc">Description (optional)</label>
                <input class="form-input" id="opBackupAllDesc" maxlength="500" autocomplete="off">
            </div>`,
            'Back up all', async () => {
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                // §4.6 B3: keep the optional fleet-backup description label.
                const descEl = document.getElementById('opBackupAllDesc');
                const desc = descEl ? descEl.value : '';
                const args = { space_id: '' };
                if (desc) args.description = desc;
                showModal('Backing up all spaces', stateLoading('Running backup for every space…'));
                let data;
                try { data = await callTool('backup_create', args); }
                catch (e) { if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false; showModal('Backup failed', panel(stateError({ title: 'Request failed' }))); return false; }
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                showModal('All-spaces backup', backupAllResult(data));
                loadBackups(epoch);
                return false;
            });
    }

    function backupAllResult(data) {
        if (!data || data.status !== 'ok') {
            return panel(serverMessage(data && data.message) || stateError({ title: 'The server refused or failed this operation.' }));
        }
        const details = Array.isArray(data.details) ? data.details : [];
        // Empty-cluster variant: spaces_total absent, only a message.
        const total = (typeof data.spaces_total === 'number') ? data.spaces_total : details.length;
        if (!details.length) {
            return panel(serverMessage(data.message) || stateEmpty({ title: 'No spaces to back up' }));
        }
        const rows = details.map(d => {
            const ok = d.status === 'created';
            const sev = ok ? 'ok' : 'error';
            const detail = ok
                ? `<span class="body-small">${esc(String(d.files ?? '—'))} files · ${esc(fmtSize(d.size))}</span>${d.backup_id ? ' ' + copyable(String(d.backup_id), truncateMiddle(String(d.backup_id), 12, 8)) : ''}`
                : serverMessage(d.message);
            return `<tr><td>${copyable(String(d.space_id || ''))}</td><td>${statusDot(sev, d.status || 'unknown')}</td><td>${detail}</td></tr>`;
        }).join('');
        const summary = `<p class="body-small">${esc(numOr(data.spaces_backed_up))} backed up · ${esc(numOr(data.spaces_failed))} failed · ${esc(String(total))} total.</p>`;
        return summary + `<div class="table-scroll"><table class="data-table"><thead><tr><th scope="col">Space</th><th scope="col">Status</th><th scope="col">Detail</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    }

    // ── restore (typed confirmation) ──
    function confirmRestore(backupId, spaceId) {
        if (!backupId) { showToast('error', 'Missing backup id'); return; }
        if (state.spaceId && !backupId.startsWith(state.spaceId + '/')) return;
        const body = `
            <p class="body-small">Restores backup <code>${esc(backupId)}</code>${spaceId ? ` into space <code>${esc(spaceId)}</code>` : ''}.</p>
            <p class="body-small">Restores over the target space. The server refuses to restore over a mesh-participating or fail-closed space (<code>hive_status_label</code> gate).</p>
            <p class="body-small"><strong>Data only:</strong> restore never restores token allowlists. A stored global admin may re-grant with <code>space_invite_token</code>; bootstrap must use <code>admin_update_token</code> or <code>admin_bulk_update_tokens</code>. Never delete and recreate the restored space to repair access.</p>`;
        const epoch = AdminRouter.epoch;
        const op = beginModalOp();
        showDestructiveModal({
            title: 'Restore backup', bodyHtml: body, verb: 'Restore', typedConfirmation: backupId,
            onConfirm: async () => {
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                let data;
                // The unsafe-recovery flag is NEVER sent — that path is MCP-client only.
                try { data = await callTool('backup_restore', { backup_id: backupId, confirm: true }); }
                catch (e) { if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false; showModal('Restore failed', panel(stateError({ title: 'Request failed' }))); return false; }
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                if (data && data.status === 'ok') {
                    const sid = String(data.space_id || spaceId || '');
                    const link = sid ? `<p class="body-small"><a href="#/spaces/${esc(encodeURIComponent(sid))}">Open ${esc(sid)}</a></p>` : '';
                    showModal('Restore complete', `<div class="state state-success">${icon('check')}<h3>Restored</h3><p class="body-small">${esc(numOr(data.files_restored))} file(s) restored${sid ? ` to ${esc(sid)}` : ''}.</p><p class="body-small"><strong>Access was not restored.</strong> A stored global admin may use <code>space_invite_token</code>; bootstrap must use <code>admin_update_token</code> or <code>admin_bulk_update_tokens</code>. Never delete and recreate this space to repair access.</p>${link}</div>`);
                    loadBackups(epoch);
                    return false;
                }
                // not_found is a NEUTRAL state (§5(a)/§5.8.1), never a red error.
                if (data && data.status === 'not_found') {
                    showModal('Backup not found', `<div class="state">${icon('backups')}<h3>Backup not found</h3>${serverMessage(data.message) || '<p class="body-small">This backup was not found — it may have been deleted.</p>'}</div>`);
                    loadBackups(epoch);
                    return false;
                }
                // UNIFORM fail-closed for EVERY restore error (§5(a)/D7: never
                // parse the server message to pick cause-specific copy). The
                // verbatim message states the real cause; the static note is
                // general, non-causal doctrine.
                showModal('Restore failed', restoreErrorHtml(data));
                return false;
            },
        });
    }

    function restoreErrorHtml(data) {
        return `<div class="state state-error" role="alert">${icon('alert')}<div class="op-restore-error">
            <h3>Restore refused or failed</h3>
            ${serverMessage(data && data.message)}
            <p class="body-small op-restore-doctrine">Restoring over mesh-participating or fail-closed state is refused by design. If the target space still exists, it must be deleted first — this console does not chain delete-then-restore. The unsafe-recovery path is an MCP-client operation, not a console action.</p>
        </div></div>`;
    }

    // ── delete backup (typed confirmation) ──
    function confirmDeleteBackup(backupId) {
        if (!backupId) { showToast('error', 'Missing backup id'); return; }
        if (state.spaceId && !backupId.startsWith(state.spaceId + '/')) return;
        const body = `<p class="body-small">Permanently deletes this backup archive.</p><p class="mono-block">${esc(backupId)}</p>`;
        const epoch = AdminRouter.epoch;
        const op = beginModalOp();
        showDestructiveModal({
            title: 'Delete backup', bodyHtml: body, verb: 'Delete', typedConfirmation: backupId,
            onConfirm: async () => {
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                let data;
                try { data = await callTool('backup_delete', { backup_id: backupId, confirm: true }); }
                catch (e) { if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false; showToast('error', 'Request failed'); return true; }
                if (AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive()) return false;
                if (data && data.status === 'deleted') {
                    showToast('ok', `Backup deleted (${numOr(data.files_deleted)} files)`);
                    loadBackups(epoch);
                    return true;
                }
                // not_found: the backup is already gone — neutral, not an error.
                if (data && data.status === 'not_found') {
                    showToast('ok', 'Backup already removed');
                    loadBackups(epoch);
                    return true;
                }
                showModal('Delete failed', panel(serverMessage(data && data.message) || stateError({ title: 'The server refused or failed this operation.' })));
                return false;
            },
        });
    }

    // ───────────────────────── action registration ─────────────────────────

    registerAction('op-backups-refresh', () => AdminRouter.refresh());
    registerAction('op-backup-create', () => openCreateBackup());
    registerAction('op-backup-all', () => { if (isAdmin()) backupAll(); });
    registerAction('op-backup-restore', (d) => confirmRestore(d.backupId, d.space));
    registerAction('op-backup-delete', (d) => confirmDeleteBackup(d.backupId));

    AdminViews.register('operator', render);
})();
