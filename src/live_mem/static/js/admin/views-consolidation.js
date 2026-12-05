/**
 * Consolidation view (P8-4, issue #142) — route #/consolidation.
 *
 * Jobs-first operation view with on-demand notes-to-consolidate scan
 * (contract §4.8 K1–K6, §5.5). Real data only: every widget consumes exactly
 * the fields the real tools return (bank_consolidation_queues / _status /
 * bank_consolidate / bank_stale_spaces). One PortalRefresh registration owns
 * optional lane/detail reads. Automatic cycles use explicit loaded IDs.
 * Stale scans and mutations remain manual; job IDs are never persisted.
 *
 * Escaping (contract §7.3.3 R1–R6): every dynamic value passes through the
 * shell esc() at its interpolation site; dataset values re-escaped when reused
 * in HTML; data-* JSON payloads are JSON.stringify then esc; server text
 * renders only through serverMessage()/textContent, never parsed. All actions
 * flow through the shell [data-action] delegate (no inline handlers, CSP-safe).
 */
(function () {
    'use strict';

    // View-local, in-memory state (contract §3.1.1 — not URL state). Persists
    // for the session like the inherited threshold behavior; never persisted.
    const state = {
        staleMode: false,
        thresholds: { minNotes: 5, minAgeDays: 5 },
        staleData: null,        // last bank_stale_spaces payload while in stale mode
        identity: {},           // cached ctx.identity (never a fresh probe)
        owner: null,            // unique session marker (token_hash); null = unproven → cache never retained
        scope: '',              // optional route spaceId; does not widen a request
        data: null, lastSuccess: null,
        sessionGeneration: null,
        renderSeq: 0, ctx: null, inspector: null,
        page: null,             // React document only: the published presentation (#1198)
        bulk: null,             // React document only: the all-stale dialog
    };

    const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

    // The React page consumes display-ready view models directly. Historical
    // markup helpers remain usable without creating unrendered placeholders.
    function reactOwned() {
        return typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.consolidationView.external();
    }

    // #1198 recovery: in the React document the owner draws the whole screen.
    // This view still owns every read, guard, derivation and action, and
    // publishes a copied snapshot with bound callbacks instead of markup.
    function owned() {
        return !!state.page && reactOwned();
    }

    function deepFreeze(value) {
        if (value && typeof value === 'object') { Object.values(value).forEach(deepFreeze); Object.freeze(value); }
        return value;
    }

    function bulkCurrent() {
        return !!(state.bulk && state.bulk.open && modalOpCurrent(state.bulk.op));
    }

    function publish() {
        const page = state.page;
        if (!owned() || !page.mount.isConnected || !sessionActive() || !sessionGenerationIsCurrent(state.sessionGeneration)) return false;
        const inspector = inspectorCurrent(state.inspector) ? state.inspector : null;
        const bulk = bulkCurrent() ? state.bulk : null;
        // No mutable controller state crosses the presentation boundary.
        const snapshot = JSON.parse(JSON.stringify({
            scope: state.scope, embedded: page.embedded, invalid: page.invalid, unavailable: page.unavailable,
            subtitle: state.data ? subtitleView(state.data) : null,
            lanes: state.data ? (({ jobs, ...view }) => view)(lanesView(state.data)) : null,
            lanesError: page.lanesError,
            freshness: { lastSuccess: state.lastSuccess, stale: page.freshnessStale, message: page.freshnessMessage },
            stale: page.embedded ? null : { open: state.staleMode, draft: page.draft, scan: staleView(page.staleScan) },
            inspector: inspector && {
                jobId: inspector.id, lastSuccess: inspector.lastSuccess, stale: inspector.stale, error: inspector.error,
                refreshUnavailable: inspector.refreshUnavailable === true, job: inspector.data ? jobView(inspector.data) : null,
            },
            bulk: bulk && {
                title: bulk.title, phase: bulk.phase, message: bulk.message, spaces: bulk.spaces, scopeCopy: bulk.scopeCopy,
                detail: bulk.detail || '', results: bulk.results, aborted: bulk.aborted, planned: bulk.planned, submitting: bulk.submitting === true,
            },
        }));
        const live = () => state.page === page && page.mount.isConnected && sessionActive()
            && sessionGenerationIsCurrent(state.sessionGeneration);
        HivemindLegacyHost.consolidationView.publish(Object.freeze({
            mount: page.mount, snapshot: deepFreeze(snapshot),
            change(name, value) {
                if (!live() || !Object.hasOwn(page.draft, name)) return;
                page.draft = { ...page.draft, [name]: Number.isFinite(value) ? value : null };
                publish();
            },
            dismissInspector() {
                if (!live() || !inspector || state.inspector !== inspector) return;
                inspector.open = false;
                publish();
            },
            dismissBulk() {
                if (!live() || !bulk || state.bulk !== bulk) return;
                bulk.open = false;
                publish();
            },
            confirmBulk() {
                if (!live() || !bulk || state.bulk !== bulk || !bulkCurrent() || bulk.phase !== 'confirm' || bulk.submitting) return;
                bulk.submitting = true;
                publish();
                void bulk.confirm();
            },
        }));
        return true;
    }

    // The all-stale dialog: the legacy modal, or the published one. A later
    // phase reopens a dismissed dialog, as the shared legacy modal does.
    function bulkModal(op, title, view) {
        if (!owned()) return false;
        state.bulk = { op, title, open: true, phase: 'message', message: '', spaces: [], scopeCopy: '', results: [], aborted: false, planned: 0, ...view };
        publish();
        return true;
    }

    function laneActive(lane) {
        return !!(lane && (lane.running_job || (typeof lane.queued_count === 'number' && lane.queued_count > 0)
            || lane.manual_compaction?.status === 'running'
            || (Array.isArray(lane.queued_jobs) && lane.queued_jobs.length)));
    }

    function anyLaneActive(data) {
        return !!(data && Array.isArray(data.lanes) && data.lanes.some(laneActive));
    }

    // Space ids painted by the last full load: the live tick re-reads exactly
    // these lanes by explicit space_ids, which the server answers from the
    // token's access rules and the in-memory queue registry (§5.5.1: no space
    // scan; authentication's own token-registry read applies as to any request).
    function laneIds(data) {
        return scopedItems(data && data.lanes).map(l => l.space_id).filter(Boolean);
    }

    function inspectorCurrent(inspector) {
        if (!inspector || state.inspector !== inspector || !modalOpCurrent(inspector.op)) return false;
        // The published inspector is current while its drawer is open on this page.
        if (inspector.published) return inspector.open && owned() && state.page.mount.isConnected;
        return !!(inspector.node && inspector.node.isConnected && modalOpen());
    }

    function detailActive() {
        const inspector = state.inspector;
        return inspectorCurrent(inspector) && ['running', 'queued'].includes(inspector.data && inspector.data.status);
    }

    async function refreshView({ automatic, isCurrent }) {
        if (!sessionActive()) return { follow: false };
        const epoch = state.ctx.epoch;
        let failure = null, lanesRead = false;
        const manualDetail = !automatic && inspectorCurrent(state.inspector) && state.inspector.manual;
        if (!manualDetail) {
            try {
                await loadLanes(epoch, automatic ? laneIds(state.data) : undefined, isCurrent);
                lanesRead = true;
            } catch (error) { failure = error; }
        }
        if (!isCurrent()) return;
        const inspector = state.inspector;
        if (inspectorCurrent(inspector)) {
            const jobs = scopedItems(state.data && state.data.lanes).flatMap(lane =>
                [lane.running_job, lane.manual_compaction, ...(Array.isArray(lane.queued_jobs) ? lane.queued_jobs : []),
                    ...(Array.isArray(lane.latest_jobs) ? lane.latest_jobs : [])]);
            const embedded = lanesRead && jobs.find(job => job && job.job_id === inspector.id);
            if (inspector.manual || (lanesRead && detailActive() && !embedded)) {
                try { await readInspector(inspector, isCurrent); }
                catch (error) { failure = error; }
            } else if (embedded && detailActive()) {
                paintInspector(inspector, embedded);
            } else if (!lanesRead && detailActive()) {
                paintJobStale(failure);
            }
        }
        if (failure) throw failure;
        return { follow: anyLaneActive(state.data) || detailActive() };
    }

    function hasManage() {
        const perms = state.identity && Array.isArray(state.identity.permissions)
            ? state.identity.permissions : [];
        return perms.includes('manage') || perms.includes('admin');
    }

    // Modal-instance token: bumped each time this view opens a modal, so a slow
    // or out-of-order continuation drops instead of overwriting or closing a
    // NEWER modal opened on the same route. Checked
    // alongside the navigation epoch before any modal/close effect.
    let _modalOp = 0;
    let _modalSession = null;
    function beginModalOp() { _modalSession = currentSessionGeneration(); return ++_modalOp; }
    function modalOpCurrent(t) { return _modalOp === t && sessionGenerationIsCurrent(_modalSession); }

    // Stale-scan generation: a later scan (e.g. different thresholds) bumps this,
    // so an earlier scan resolving out of order drops instead of overwriting the
    // newer result / state.staleData.
    let _staleGen = 0;

    // Session-ownership boundary (§3.1.4): logout / 401 wipes the shell but does
    // not bump the route epoch, so a continuation must ALSO verify the session is
    // still active before any DOM/toast/modal effect or further batch request —
    // otherwise it could repaint privileged UI behind the login overlay, or a
    // batch could keep mutating (even under a NEW login). `livemem_auth` is
    // HttpOnly, so we read the shell's own login-overlay visibility as the signal.
    function sessionActive() {
        const ov = document.getElementById('loginOverlay');
        return !ov || ov.classList.contains('hidden');
    }

    // ───────────────────────── header / layout ─────────────────────────

    function guaranteeView(value, subject = 'job') {
        const code = typeof value === 'string' && value.trim() ? value : '';
        const state = subject === 'queue' ? 'Queued work' : 'Job state';
        if (code === 'durable') return { code, label: 'Durable', help: `${state} is persisted in the authority store.` };
        if (code === 'in_memory_best_effort') return { code, label: 'In-memory, best effort',
            help: `${state} is held in server memory and does not survive a restart.` };
        return { code, unrecognizedCode: code, label: 'Unknown',
            help: subject === 'queue' ? 'Queue persistence is unknown.' : 'Job persistence is unknown.' };
    }

    function queueGuarantees(lanes) {
        const groups = new Map();
        for (const lane of lanes) {
            const { code, label, help } = guaranteeView(lane.guarantee, 'queue');
            if (!groups.has(label)) groups.set(label, { label, help, codes: new Set() });
            if (code) groups.get(label).codes.add(code);
        }
        return { entries: [...groups.values()], mixed: groups.size > 1 };
    }

    function historyNote(jobs) {
        if (!jobs.length) return 'This view shows recent job history only.';
        // A withheld job contributes no evidence about its persistence or the lane's.
        const visible = jobs.filter(job => job.redacted !== true);
        if (!visible.length) return 'Job guarantees are unavailable for these recent records.';
        const labels = new Set(visible.map(job => guaranteeView(job.guarantee).label));
        const withheld = visible.length < jobs.length ? ' Some job guarantees are unavailable.' : '';
        if (labels.size > 1) return 'Recent job history has mixed guarantees. See each receipt for its reported guarantee.' + withheld;
        if (labels.has('Durable')) return 'Showing recent jobs stored in the authority database.' + withheld;
        if (labels.has('In-memory, best effort')) return 'Showing recent in-memory jobs. Their state does not survive a restart.' + withheld;
        return 'Showing recent jobs with unknown persistence.' + withheld;
    }

    // Presentation-neutral derivations shared by both documents.
    function subtitleView(data) {
        return { live: anyLaneActive(data) ? 'Jobs are in progress. Use Auto-refresh to follow them.' : '' };
    }

    function headerActions() {
        return `<button type="button" class="btn btn-secondary btn-sm" data-action="consol-refresh">${icon('refresh')}<span>Refresh</span></button>
            <button type="button" class="btn btn-primary btn-sm" data-action="consol-picker">${icon('plus')}<span>Start a consolidation</span></button>`;
    }

    function scopedItems(items) {
        return (Array.isArray(items) ? items : []).filter(item => item && (!state.scope || item.space_id === state.scope));
    }

    function subtitle(data) {
        const { live } = subtitleView(data);
        return live ? `<p class="consol-subtitle body-small">${live}</p>` : '';
    }

    function paintFreshness(error) {
        if (owned()) {
            state.page.freshnessStale = !!error;
            state.page.freshnessMessage = error ? String(error.message || '') : '';
            publish();
            return;
        }
        const el = document.getElementById('consolFreshness');
        if (!el) return;
        const updated = state.lastSuccess ? `Last updated ${renderTimestamp(state.lastSuccess)}` : '';
        el.innerHTML = error
            ? `<div class="state-degraded body-small" role="status">${statusDot('warn', 'Consolidation data is stale')} ${updated}${serverMessage(error.message || '')}</div>`
            : `<p class="body-small text-muted">${updated}</p>`;
    }

    // ───────────────────────── render entry ─────────────────────────

    function render(contentEl, params, ctx) {
        const identity = (ctx && ctx.identity) || {};
        // Confidentiality (§3.1.4) — FAIL CLOSED. The stale-scan cache may persist
        // across renders ONLY when we can positively prove the same session. The
        // one unique session identity is the authenticated token_hash; client_name
        // is explicitly NON-unique (two distinct tokens can share a name), so it
        // must never stand in as the owner marker. When token_hash is absent
        // (non-token auth, or a degraded whoami) we cannot prove sameness, so we
        // drop the cache unconditionally rather than risk repainting a prior
        // token's rows for a different operator. Server now returns token_hash for
        // token auth independent of best-effort enrichment; this stays as
        // defense-in-depth for every path that still lacks it. See PR #159 / #164.
        const owner = (identity && typeof identity.token_hash === 'string' && identity.token_hash)
            ? identity.token_hash : null;
        // The SENSITIVE state is the cached bank_stale_spaces rows (staleData):
        // drop them whenever the owner is unprovable (null) OR has changed, so
        // renderStalePanel can never repaint one operator's rows under another.
        // The staleMode toggle itself is not sensitive; only reset it on a real
        // owner change, otherwise a null-owner session (non-token auth) could
        // never keep the panel open — its own activation refresh would cancel it.
        if (owner === null || owner !== state.owner) state.staleData = null;
        if (owner !== state.owner) state.staleMode = false;
        const generation = currentSessionGeneration();
        const scope = params && typeof params.spaceId === 'string' ? params.spaceId : '';
        if (owner === null || owner !== state.owner || generation !== state.sessionGeneration || scope !== state.scope) {
            state.data = null; state.lastSuccess = null; state.staleData = null;
        }
        state.scope = scope;
        state.sessionGeneration = generation;
        state.renderSeq += 1;
        state.owner = owner;
        state.identity = identity;
        state.inspector = null;
        state.ctx = { ...ctx, sessionGeneration: generation };
        const epoch = ctx ? ctx.epoch : AdminRouter.epoch;
        // Only the post-submission refresh carries the all-stale summary over.
        if (!state.bulk || state.bulk.keepFor !== state.renderSeq || !owned()) state.bulk = null;
        else state.bulk.keepFor = null;
        state.page = null;
        if (reactOwned()) {
            contentEl.innerHTML = '<div class="consolidation-page-mount"></div>';
            state.page = {
                mount: contentEl.firstElementChild, embedded: params && params.embedded === true && !!scope,
                invalid: !!scope && !SPACE_ID_RE.test(scope), unavailable: '', lanesError: null,
                freshnessStale: false, freshnessMessage: '', staleScan: { phase: 'idle' },
                draft: { minNotes: state.thresholds.minNotes, minAgeDays: state.thresholds.minAgeDays },
            };
            if (state.page.invalid) { publish(); return; }
        }
        if (scope && !SPACE_ID_RE.test(scope)) {
            contentEl.innerHTML = `<div class="page consolidation-page">${pageHeader('Consolidation')}${panel(stateError({ title: 'Invalid space id' }))}<a href="#/consolidation">All spaces</a></div>`;
            return;
        }
        const embedded = params && params.embedded === true && !!scope;
        const initialLane = embedded && params.initialLane && typeof params.initialLane === 'object'
            ? { ...params.initialLane, space_id: scope } : null;
        if (initialLane) {
            state.data = { status: 'ok', lanes: [initialLane],
                parallelism_model: initialLane.parallelism_model, worker_process_model: initialLane.worker_process_model };
            state.lastSuccess = new Date().toISOString();
        }
        if (owned()) {
            if (!embedded) renderStalePanel(epoch);
        } else {
            contentEl.innerHTML = `<div class="${embedded ? 'consolidation-page' : 'page consolidation-page'}">
                ${embedded ? `<div class="panel-header"><h2>Consolidation</h2><div class="page-header-actions">${headerActions()}</div></div>` : pageHeader('Consolidation', headerActions())}
                ${scope && !embedded ? `<p class="consol-scope-filter body-small">Space: <strong>${esc(scope)}</strong> · <a href="#/consolidation">All spaces</a></p>` : ''}
                <div id="consolSubtitle"></div><div id="consolFreshness" class="consol-freshness"></div>
                <div id="consolLanes">${panel(stateLoading('Loading consolidation jobs…'))}</div>
                ${embedded ? '' : '<div id="consolStale"></div>'}
            </div>`;
            if (!embedded) renderStalePanel(epoch);
            if (state.data) {
                document.getElementById('consolSubtitle').innerHTML = subtitle(state.data);
                paintLanes(state.data);
                paintFreshness();
            }
        }
        PortalRefresh.register({ refresh: refreshView, canAuto: () => sessionActive()
            && (anyLaneActive(state.data) || detailActive()) }, state.ctx);
        if (!PortalRefresh.state().available) {
            if (owned()) state.page.unavailable = 'Refresh unavailable. Sign out and sign in again.';
            else {
                const unavailable = stateUnavailable('Refresh unavailable. Sign out and sign in again.');
                document.getElementById(state.data ? 'consolFreshness' : 'consolLanes').innerHTML = unavailable;
            }
            publish();
            return;
        }
        publish();
        if (!initialLane) void PortalRefresh.refresh().catch(() => {});
        // #651: a Space Active work row opens this existing inspector once.
        if (embedded && typeof params.inspectJobId === 'string' && params.inspectJobId) void inspectJob(params.inspectJobId);
    }

    // ───────────────────────── lanes ─────────────────────────

    // Full load (liveIds absent — load, manual Refresh, after-action): space_ids
    // "" lets the server resolve the visible spaces (storage-backed scan).
    // Live tick (liveIds present): the painted ids only — in-memory read.
    async function loadLanes(epoch, liveIds, isCurrent = () => true) {
        const generation = state.sessionGeneration;
        const seq = state.renderSeq;
        const current = () => isCurrent() && AdminRouter.epoch === epoch && sessionActive()
            && sessionGenerationIsCurrent(generation) && seq === state.renderSeq;
        if (!current()) return;
        const spaceIds = Array.isArray(liveIds) ? liveIds.join(',') : state.scope;
        // Never turn an empty automatic scope into a storage inventory.
        if (Array.isArray(liveIds) && !liveIds.length) return;
        let data;
        try { data = await callTool('bank_consolidation_queues', { space_ids: spaceIds }); }
        catch (_) { data = { status: 'error', message: 'Request failed' }; }
        if (!current()) return;
        if (!data || data.status !== 'ok' || !Array.isArray(data.lanes)) {
            if (state.data) paintFreshness(data || {});
            else paintLanesError(data || {});
            throw new Error(data && data.message || 'Consolidation read failed');
        }
        const retainedDenials = Array.isArray(liveIds) && state.data
            ? scopedItems(state.data.denied_spaces).filter(item => !liveIds.includes(item.space_id)) : [];
        data = { ...data, lanes: scopedItems(data.lanes), denied_spaces: retainedDenials.concat(scopedItems(data.denied_spaces)) };
        state.data = data;
        state.lastSuccess = new Date().toISOString();
        // The React document's subtitle is part of the published screen.
        const sub = owned() ? null : document.getElementById('consolSubtitle');
        if (sub) sub.innerHTML = subtitle(data);
        paintLanes(data);
        paintFreshness();
    }

    function paintLanesError(data) {
        // §5.0 sentinels (truncated / rate_limited / read_only) are not retryable
        // errors — render the dedicated NOT-AVAILABLE state with their message.
        const sentinel = !!(data && (data.status === 'truncated' || data.status === 'rate_limited' || data.status === 'read_only'));
        if (owned()) {
            state.page.lanesError = { unavailable: sentinel, message: String(data && data.message || '') };
            publish();
            return;
        }
        const el = document.getElementById('consolLanes');
        if (!el) return;
        if (sentinel) {
            el.innerHTML = panel(stateUnavailable(data.message));
            return;
        }
        el.innerHTML = panel(stateError({
            title: "Couldn't load consolidation jobs",
            message: data && data.message,
            retryAction: 'consol-refresh',
        }));
    }

    function barView(progress) {
        const nd = progress.notes_done;
        const nt = progress.notes_total;
        const bd = progress.batches_done;
        const bt = progress.batches_total;
        // Keep phase/label RAW; escape once at each sink (the aria-label and the
        // visible meta) — never pre-escape, or the aria-label double-escapes.
        const phase = progress.phase ? String(progress.phase) : '';
        let pct = null;
        let label = '';
        if (Number.isFinite(nt) && nt > 0 && Number.isFinite(nd) && nd >= 0) {
            pct = Math.min(100, Math.round((nd / nt) * 100));
            label = `${nd}/${nt} notes`;
        } else if (Number.isFinite(bt) && bt > 0 && Number.isFinite(bd) && bd >= 0) {
            pct = Math.min(100, Math.round((bd / bt) * 100));
            label = `${bd}/${bt} batches`;
        }
        return { pct, label, phase };
    }

    function progressBar(progress) {
        if (!progress) return '';
        const { pct, label, phase } = barView(progress);
        const barInner = pct === null
            ? `<span class="consol-bar-fill consol-bar-indeterminate"></span>`
            : `<span class="consol-bar-fill" style="width:${pct}%"></span>`;
        const meta = [phase, label].filter(Boolean).map(esc).join(' · ');
        return `<div class="consol-progress" role="img" aria-label="Progress as of last refresh: ${esc(label || phase || 'in progress')}">
            <div class="consol-bar">${barInner}</div>
            <div class="consol-progress-meta body-small">${meta}<span class="consol-asof"> · as of last refresh</span></div>
        </div>`;
    }

    // #779 — one tile per note selected by the job, anchored to the job's own
    // frozen selection: ordinal i belongs to lot ceil(i / batch_size), lots run
    // in order and stop at the first failure. Tiles are anonymous ordinals; no
    // note identity, short_read order or per-note percentage is ever used.
    const MAX_TILES = 1000;
    const TILE_LABELS = { done: 'Consolidated', active: 'Processing', pending: 'Waiting', error: 'Error', unconfirmed: 'Not confirmed' };
    // Selection size per job, first seen wins: a later payload for the same
    // job that reports another selection never reflows its tiles.
    const selectionPins = new Map();

    function int(value) { return Number.isSafeInteger(value) ? value : null; }

    function tileModel(job) {
        const unavailable = reason => ({ available: false, reason });
        if (!job || typeof job !== 'object' || job.kind === 'manual_compaction') return unavailable('none');
        const p = job.progress && typeof job.progress === 'object' ? job.progress : {};
        const result = job.result && typeof job.result === 'object' ? job.result : {};
        const total = int(p.notes_total), size = int(p.batch_size);
        if (total === null) return unavailable(job.status === 'queued' || p.phase === 'queued' ? 'selection_pending' : 'missing');
        if (total === 0) return unavailable('empty');
        const lots = int(p.batches_total), lotsDone = int(p.batches_done), notesDone = int(p.notes_done);
        if (total < 0 || size === null || size < 1 || lots !== Math.ceil(total / size)
            || lotsDone === null || lotsDone < 0 || lotsDone > lots
            || notesDone === null || notesDone < 0 || notesDone > total) return unavailable('inconsistent');
        if (job.job_id) {
            const key = `${job.space_id || ''}/${job.job_id}`;
            const pin = selectionPins.get(key);
            if (pin && (pin.total !== total || pin.size !== size)) return unavailable('selection_changed');
            if (!pin) {
                if (selectionPins.size >= 200) selectionPins.delete(selectionPins.keys().next().value);
                selectionPins.set(key, { total, size });
            }
        }
        const running = job.status === 'running';
        let activeLot = null, errorLot = null, confirmed = notesDone, unconfirmedStop = false;
        if (running) {
            // While running, processed notes are exactly the completed lots.
            if (notesDone !== Math.min(lotsDone * size, total)) return unavailable('inconsistent');
            if (['batch_running', 'batch_retry_wait'].includes(p.phase)) {
                if (int(p.current_batch) !== lotsDone + 1) return unavailable('inconsistent');
                activeLot = lotsDone + 1;
            }
        } else if (job.status !== 'queued') {
            // A terminal job confirms notes only through its terminal result.
            // Cancellation and crash keep intermediate progress without these
            // counters: completed lots then stay "not confirmed".
            const resultNotes = int(result.notes_processed), resultLots = int(result.batches_completed);
            if (resultNotes === null || resultLots === null) { confirmed = 0; unconfirmedStop = lotsDone > 0; }
            else if (resultNotes !== notesDone || resultLots !== lotsDone) return unavailable('inconsistent');
            if (job.status === 'failed' && result.failed_batch !== undefined && result.failed_batch !== null) {
                errorLot = int(result.failed_batch);
                if (errorLot === null || errorLot <= lotsDone || errorLot > lots) return unavailable('inconsistent');
            }
        }
        const terminal = ['succeeded', 'failed'].includes(job.status);
        // The text fallback reports only the confirmed count, like the tiles.
        if (total > MAX_TILES) return { available: false, reason: 'too_many', total, notesDone: confirmed, terminal };
        const states = [];
        for (let i = 1; i <= total; i += 1) {
            const lot = Math.ceil(i / size);
            states.push(lot <= lotsDone ? (i <= confirmed ? 'done' : 'unconfirmed')
                : lot === activeLot ? 'active' : lot === errorLot ? 'error' : 'pending');
        }
        const counts = { done: 0, active: 0, pending: 0, error: 0, unconfirmed: 0 };
        states.forEach(s => { counts[s] += 1; });
        return { available: true, states, counts, total, size, lots, lotsDone, notesDone: confirmed, activeLot, errorLot,
            retrying: activeLot !== null && p.phase === 'batch_retry_wait', terminal, unconfirmedStop };
    }

    // Source cleanup is a separate run-level step: counts only, never per tile.
    function sourcesText(job, model) {
        const r = job.result && typeof job.result === 'object' ? job.result : null;
        if (!r || !model.terminal) return '';
        const deleted = int(r.notes_deleted), failed = int(r.notes_delete_failed);
        if (deleted === null || deleted < 0 || deleted > model.total) return 'Source cleanup was not reported.';
        const kept = model.total - deleted;
        const parts = [`Source notes removed from SHORT after confirmation: ${deleted} of ${model.total}`];
        if (kept > 0) parts.push(`${kept} kept in SHORT`);
        if (failed !== null && failed > 0) parts.push(`${failed} could not be removed`);
        return `${parts.join(' · ')}.`;
    }

    function sourcesLine(job, model) {
        const text = sourcesText(job, model);
        return text ? `<p class="consol-sources body-small">${esc(text)}</p>` : '';
    }

    const TILE_UNAVAILABLE = {
        selection_pending: 'Notes are selected when the job starts.',
        empty: 'No notes were selected.',
        too_many: 'Too many notes to draw; see the counters.',
        selection_changed: 'Per-note progress unavailable: the reported selection changed for this job.',
        inconsistent: 'Per-note progress unavailable: the reported counters are inconsistent.',
        missing: 'Per-note progress unavailable for this job.',
    };

    // Display-ready tiles of one job for the React owner: the same texts and
    // states as progressTiles(), run-length encoded in drawing order.
    function tilesView(job) {
        if (job && job.kind === 'manual_compaction') {
            return job.progress ? { type: 'bar', ...barView(job.progress) } : null;
        }
        const model = tileModel(job);
        if (!model.available) {
            if (model.reason === 'none') return null;
            return { type: 'unavailable', text: TILE_UNAVAILABLE[model.reason],
                counters: model.reason === 'too_many' ? `${model.notesDone}/${model.total} notes processed.` : '',
                sources: model.reason === 'too_many' ? sourcesText(job, model) : '' };
        }
        const text = tileText(model);
        const runs = [];
        model.states.forEach(s => {
            if (runs.length && runs[runs.length - 1][0] === s) runs[runs.length - 1][1] += 1;
            else runs.push([s, 1]);
        });
        return { type: 'tiles', done: model.notesDone, total: model.total, lotLabel: text.lotLabel,
            summary: text.summary, pendingLabel: text.pendingLabel, runs,
            legend: text.legend.map(s => [s, s === 'pending' ? text.pendingLabel : TILE_LABELS[s]]),
            sources: sourcesText(job, model) };
    }

    function tileText(model) {
        const c = model.counts;
        const lotLabel = model.activeLot !== null ? `Batch ${model.activeLot} of ${model.lots}${model.retrying ? ' · waiting to retry' : ''}`
            : model.unconfirmedStop ? `${model.lotsDone} of ${model.lots} batches written before the stop, not confirmed`
                : `${model.lotsDone} of ${model.lots} batches completed`;
        const pendingLabel = model.terminal ? 'Not processed' : 'Waiting';
        const summary = [`${model.total} notes in ${model.lots} batches of up to ${model.size}`,
            `${c.done} consolidated`, c.unconfirmed ? `${c.unconfirmed} not confirmed` : '',
            c.active ? `${c.active} processing in batch ${model.activeLot}` : '', c.error ? `${c.error} in failed batch ${model.errorLot}` : '',
            c.pending ? `${c.pending} ${pendingLabel.toLowerCase()}` : ''].filter(Boolean).join(', ');
        const legend = ['done', 'active', 'pending', 'error', 'unconfirmed']
            .filter(s => c[s] || (s === 'done' || (s === 'pending' && !model.terminal) || (s === 'active' && !model.terminal)));
        return { lotLabel, pendingLabel, summary, legend };
    }

    function progressTiles(job) {
        if (job && job.kind === 'manual_compaction') return progressBar(job.progress);
        const model = tileModel(job);
        if (!model.available) {
            if (model.reason === 'none') return '';
            const counters = model.reason === 'too_many' ? ` ${model.notesDone}/${model.total} notes processed.` : '';
            return `<div class="consol-tiles consol-tiles-unavailable body-small">${esc(TILE_UNAVAILABLE[model.reason] + counters)}${model.reason === 'too_many' ? sourcesLine(job, model) : ''}</div>`;
        }
        const { lotLabel, pendingLabel, summary, legend: legendStates } = tileText(model);
        const tiles = model.states.map((s, index) => `<span class="consol-tile consol-tile-${s}" title="Note ${index + 1} · ${s === 'pending' ? pendingLabel : TILE_LABELS[s]}"></span>`).join('');
        const legend = legendStates
            .map(s => `<li><span class="consol-tile consol-tile-${s}" aria-hidden="true"></span>${esc(s === 'pending' ? pendingLabel : TILE_LABELS[s])}</li>`).join('');
        return `<div class="consol-tiles">
            <div class="consol-tiles-counters body-small"><span><span class="mono-data">${esc(String(model.notesDone))}/${esc(String(model.total))}</span> notes processed</span><span>${esc(lotLabel)}</span><span class="consol-asof">as of last refresh</span></div>
            <div class="consol-tile-grid" role="img" aria-label="${esc('Per-note progress as of last refresh: ' + summary + '.')}">${tiles}</div>
            <ul class="consol-tile-legend body-small" aria-label="Legend">${legend}</ul>
            ${sourcesLine(job, model)}
        </div>`;
    }

    function collectJobs(lanes) {
        const active = [], history = [], undated = [], unreported = [], seen = new Set();
        const add = (job, sid, fromQueue) => {
            if (!job || typeof job !== 'object') return;
            const id = typeof job.job_id === 'string' ? job.job_id : '';
            const key = sid + '/' + id;
            if (id && seen.has(key)) return;
            if (id) seen.add(key);
            const item = { ...job, space_id: sid };
            if (job.status === 'running' || job.status === 'queued') active.push(item);
            else if (!fromQueue && ['succeeded', 'failed'].includes(job.status)) {
                if (typeof job.finished_at === 'string' && Number.isFinite(Date.parse(job.finished_at))) history.push(item);
                else undated.push(item);
            }
            else unreported.push(item);
        };
        // Active registry entries win over duplicate/inconsistent history.
        lanes.forEach(lane => {
            add(lane.running_job, lane.space_id, true);
            add(lane.manual_compaction, lane.space_id, false);
            (Array.isArray(lane.queued_jobs) ? lane.queued_jobs : []).forEach(job => add(job, lane.space_id, true));
        });
        lanes.forEach(lane => (Array.isArray(lane.latest_jobs) ? lane.latest_jobs : []).forEach(job => add(job, lane.space_id, false)));
        history.sort((a, b) => Date.parse(b.finished_at) - Date.parse(a.finished_at));
        return { active, history: history.concat(undated), unreported };
    }

    function notesSelection(job) {
        const consolidation = !job.kind || job.kind === 'consolidation';
        const title = consolidation ? 'Notes to consolidate' : 'Work covered';
        const reported = typeof job.scope_label === 'string' && job.scope_label;
        if (!consolidation || job.scope !== 'agent') {
            const fallback = consolidation ? 'Notes selection unavailable' : 'Not reported';
            const defaultSelection = consolidation && job.scope === 'all_agents' ? 'All agents' : fallback;
            const label = consolidation && job.scope === 'all_agents' && job.guarantee === 'durable'
                ? defaultSelection : reported || defaultSelection;
            return { title, label };
        }

        if (job.guarantee !== 'durable') return { title, label: reported || 'Notes selection unavailable' };

        const selected = job.selected_agent;
        const name = typeof selected?.display_name === 'string' && selected.display_name.trim();
        if (name && selected.kind === 'system') return { title, label: `System agent ${name}` };
        if (!name || selected.kind !== 'owned') return { title, label: 'Agent name unavailable' };

        const label = `Agent ${name}`;
        if (selected.owned_by_viewer === true) return { title, label, summary: `${label} · Owned by you` };
        const owner = typeof selected.owner_display_name === 'string' && selected.owner_display_name.trim();
        return owner ? { title, label, summary: `${label} · Owned by ${owner}` } : { title, label };
    }

    const AUTHORS_TITLE = 'Consolidating notes from';

    function noteAuthors(job) {
        if (job.kind && job.kind !== 'consolidation' || !Array.isArray(job.note_authors)) return null;
        return job.note_authors.map(author => {
            const name = typeof author?.name === 'string' && author.name.trim();
            if ((author?.kind === 'agent' || author?.kind === 'user') && name) return { kind: author.kind, name };
            // #2863: another user's agent whose owner the reader may not see.
            if (author?.kind === 'other_agent' && name) return { kind: 'other_agent', name: `Agent ${name}`, avatar: name };
            if (author?.kind === 'system') return { kind: 'system', name: 'System agent' };
            return { kind: 'unavailable', name: 'Author unavailable' };
        });
    }

    function authorFallback(job, selection) {
        if (job.status === 'queued') return 'Waiting for consolidation to start';
        if (job.guarantee !== 'durable' && job.scope === 'agent') return selection.label;
        if (job.status === 'succeeded' && job.result?.notes_total === 0) return 'No notes';
        return 'Authors unavailable';
    }

    function receiptStamps(job) {
        return [
            ['Started at', job.started_at || ''],
            ['Last activity', job.finished_at || job.last_activity_at || job.updated_at
                || job.started_at || job.queued_at || job.requested_at || job.created_at || ''],
        ];
    }

    function scopeLabel(job) {
        const authors = noteAuthors(job);
        if (authors) {
            if (!authors.length) return 'No notes';
            if (authors.length > 2) return 'Multiple authors';
            return authors.map(author => author.name).join(' · ');
        }
        const selection = notesSelection(job);
        return selection.summary || selection.label;
    }

    // #3101: why a job stopped, read only from the closed `diagnostic` object
    // (docs/MCP_TOOLS_SPEC.md): the job's own, else its result's. Its cause is
    // a closed code; free text (error, message) is never a cause. A known code
    // has a plain-language label; any other code is shown as the code.
    const STOP_CAUSES = Object.freeze({
        provider_timeout: 'The AI provider did not answer in time.',
        provider_rate_limited: 'The AI provider limited the request rate.',
        provider_unavailable: 'The AI provider was unavailable.',
        provider_auth: 'The AI provider refused the credentials.',
        provider_quota_exhausted: 'The AI provider refused the request: the account quota is used up.',
        provider_unsupported: 'The AI provider does not support this request.',
        provider_invalid_request: 'The AI provider rejected the request as invalid.',
        provider_content_rejected: 'The AI provider rejected the content.',
        provider_invalid_response: 'The AI provider returned an invalid response.',
        provider_unconfigured: 'No AI provider is configured.',
        cooldown_active: 'A cool-down after earlier failures was still active.',
        context_window_exhausted: 'A batch is larger than the model context window.',
        correction_window_exhausted: 'A correction prompt was larger than the model context window.',
        model_invalid_json: 'The model answer was not valid JSON.',
        model_empty_response: 'The model returned an empty answer.',
        model_truncated: 'The model answer was cut off.',
        model_invalid_encoding: 'The model answer had an invalid encoding.',
        model_invalid_plan: 'The model answer was not a valid plan.',
        batch_budget_exhausted: 'The batch allowance is used up.',
        batch_budget_invalid: 'The batch allowance is invalid.',
        metadata_invalid: 'The space metadata is invalid.',
        capacity_exceeded: 'The stored content exceeds a size limit.',
        write_capacity_exceeded: 'The planned write exceeds a size limit.',
        automation_capacity: 'The automatic consolidation quota is paused.',
        journal_selection_required: 'The consolidation journal needs a note selection.',
        journal_recovery_required: 'The consolidation journal needs recovery.',
        journal_refused: 'The consolidation journal refused the change.',
        authority_refused: 'The authority store refused the change.',
        space_unavailable: 'The space is unavailable.',
        maintenance_paused: 'A backup or import of the space paused writes.',
        oauth_policy_missing: 'The worker was started without the OAuth policy.',
        effect_unsettled: 'A write is not settled: an operator must act.',
        recovery_required: 'Bank recovery is required: an operator must act.',
        storage_conflict: 'A storage write conflicted with another change.',
        storage_failed: 'A storage write failed.',
        metadata_update_failed: 'The metadata update failed.',
        finalization_failed: 'The run could not be finalized.',
        provenance_refused: 'The provenance record was refused.',
        authorization_revoked: 'The authorization of the request was revoked.',
        authorization_expired: 'The authorization of the request expired.',
        plan_refused: 'The plan was refused.',
        prompt_failed: 'The prompt could not be built.',
        unknown: 'The cause was not observed.',
    });
    const CAUSE_CODE_RE = /^[a-z][a-z0-9_]{0,63}$/;
    const plainObject = value => !!value && typeof value === 'object' && !Array.isArray(value);

    function jobDiagnostic(job) {
        if (plainObject(job?.diagnostic)) return job.diagnostic;
        return plainObject(job?.result) && plainObject(job.result.diagnostic) ? job.result.diagnostic : null;
    }

    function stopCause(job) {
        const code = jobDiagnostic(job)?.cause;
        if (typeof code !== 'string' || !CAUSE_CODE_RE.test(code)) return null;
        return { code, label: Object.hasOwn(STOP_CAUSES, code) ? STOP_CAUSES[code] : code };
    }

    // Batches a run completed and planned. A run is partial only when its result
    // says so, or when at least one batch completed and fewer than all did.
    function batchCounts(result, diagnostic) {
        const count = value => (Number.isSafeInteger(value) && value >= 0 ? value : null);
        const reported = count(result?.batches_completed);
        const acquired = count(diagnostic?.acquired?.batches);
        const completed = reported === null ? acquired : acquired === null ? reported : Math.max(reported, acquired);
        return { completed, total: count(result?.batches_total), remaining: count(diagnostic?.remaining?.batches) };
    }

    function partialRun(result, diagnostic) {
        if (plainObject(result) && (result.status === 'partial' || result.partial === true)) return true;
        const { completed, total, remaining } = batchCounts(result, diagnostic);
        return completed !== null && completed > 0 && (total !== null ? completed < total : remaining > 0);
    }

    function stopCauseLine(cause) {
        if (!cause) return '';
        const text = cause.label === cause.code ? '' : `${esc(cause.label)} `;
        return `<p class="consol-stop-cause body-small">Stop cause: ${text}<code>${esc(cause.code)}</code></p>`;
    }

    // One job row, display-ready for either document.
    function rowView(job) {
        const jid = String(job.job_id || '');
        const sid = String(job.space_id || '');
        const partial = partialRun(job.result, jobDiagnostic(job));
        const labels = { running: 'Running', queued: 'Queued', succeeded: 'Completed', failed: 'Failed' };
        const status = Object.hasOwn(labels, job.status) ? labels[job.status] : 'Unknown';
        const severity = job.status === 'failed' ? 'error' : partial || ['running', 'queued'].includes(job.status) ? 'warn' : job.status === 'succeeded' ? 'ok' : 'neutral';
        const when = ['succeeded', 'failed'].includes(job.status) ? job.finished_at : job.started_at || job.queued_at || job.requested_at;
        const active = ['running', 'queued'].includes(job.status);
        return {
            job_id: jid, space_id: sid, status, severity, partial, active,
            at: typeof when === 'string' && Number.isFinite(Date.parse(when)) ? when : '',
            atFallback: ['succeeded', 'failed'].includes(job.status) ? 'Completion time unavailable' : 'Time unavailable',
            position: job.status === 'queued' && Number.isSafeInteger(job.queue_position) && job.queue_position >= 2 ? job.queue_position : null,
            scope_label: scopeLabel(job), requested_by: job.requested_by ? String(job.requested_by) : '',
            error: job.error ? String(job.error) : '', code: status === 'Unknown' ? String(job.status || 'Not reported') : '',
            cause: stopCause(job),
            tiles: owned() && active ? tilesView(job) : null,
        };
    }

    function jobRow(job) {
        const row = rowView(job);
        const phase = statusDot(row.severity, row.status);
        const time = row.at ? renderTimestamp(row.at) : row.atFallback;
        const position = row.position !== null ? ` · Position ${esc(String(row.position))}` : '';
        const inspect = row.job_id ? `<button type="button" class="btn btn-secondary btn-sm" data-action="consol-job" data-job-id="${esc(row.job_id)}" aria-label="Inspect job ${esc(row.job_id)}">Details</button>` : '';
        return `<article class="consol-job-row">
            <div class="consol-job-heading"><a class="consol-space-name" href="${esc('#/spaces/' + encodeURIComponent(row.space_id))}">${esc(row.space_id)}</a>${phase}${inspect}</div>
            <p class="consol-job-meta body-small">${esc(row.scope_label)}${position} · ${time}${row.requested_by ? ` · Requested by ${esc(row.requested_by)}` : ''}</p>
            ${row.active ? progressTiles(job) : ''}
            ${row.partial ? '<p class="consol-partial body-small">Partial completion</p>' : ''}
            ${row.error ? serverMessage(row.error) : ''}
            ${stopCauseLine(row.cause)}
            ${row.code ? `<p class="body-small">Status code: <code>${esc(row.code)}</code></p>` : ''}
        </article>`;
    }

    function openPicker(spaceId = state.scope, spaces = scopedItems(state.data && state.data.lanes)) {
        beginModalOp();
        const lanes = scopedItems(state.data && state.data.lanes);
        openConsolidationLauncher({ spaces, lanes, spaceId, ctx: state.ctx,
            onSubmitted: () => { void PortalRefresh.refresh().catch(() => {}); } });
    }

    function deniedFooter(denied) {
        if (!Array.isArray(denied) || !denied.length) return '';
        const rows = denied.map(d => `<li>${copyable(String(d.space_id || ''))}${serverMessage(d.message)}</li>`).join('');
        return `<div class="consol-denied state-degraded" role="status">
            <div class="micro-label">${esc(String(denied.length))} space(s) not accessible</div>
            <ul class="consol-denied-list">${rows}</ul>
        </div>`;
    }

    // The lanes of the last successful read, display-ready for either document.
    function lanesView(d) {
        const lanes = scopedItems(d.lanes);
        const denied = scopedItems(d.denied_spaces).map(item => ({ space_id: String(item.space_id || ''), message: item.message ? String(item.message) : '' }));
        if (!lanes.length) return { state: denied.length ? 'denied' : 'empty', denied };
        const jobs = collectJobs(lanes);
        const diagnostics = lanes.filter(lane => !['idle', 'running', 'queued', 'failed'].includes(lane.lane_state)
            || (lane.queued_count > 0 && !(Array.isArray(lane.queued_jobs) && lane.queued_jobs.length)))
            .map(lane => `${lane.space_id} · ${lane.queued_count > 0 ? `${lane.queued_count} queued; job details unavailable` : 'Consolidation state unavailable'}`);
        return { state: 'ok', denied, diagnostics,
            historyHint: 'No completed jobs were reported for these spaces.',
            historyNote: historyNote(jobs.history),
            active: jobs.active.map(rowView), history: jobs.history.map(rowView), unreported: jobs.unreported.map(rowView), jobs };
    }

    function paintLanes(d) {
        if (owned()) {
            state.page.lanesError = null;
            publish();
            return;
        }
        const el = document.getElementById('consolLanes');
        if (!el) return;
        const focusedJob = document.activeElement && el.contains && el.contains(document.activeElement)
            ? document.activeElement.dataset && document.activeElement.dataset.jobId : null;
        const view = lanesView(d);
        const denied = scopedItems(d.denied_spaces);
        if (view.state === 'denied') {
            el.innerHTML = panel(stateUnavailable('Consolidation data is not accessible.')) + deniedFooter(denied);
            return;
        }
        if (view.state === 'empty') {
            el.innerHTML = panel(stateEmpty({ title: 'No spaces visible', hint: 'This token cannot see any consolidation lanes.' }));
            return;
        }
        const jobs = view.jobs;
        const section = (title, items, empty, hint) => panel(`<div class="panel-header"><h2>${title}</h2><span class="count-pill">${esc(String(items.length))}</span></div>
            <div class="consol-job-list">${items.length ? items.map(jobRow).join('') : stateEmpty({ title: empty, hint })}</div>`);
        const diagnostics = view.diagnostics.map(line => `<p class="body-small">${esc(line)}</p>`).join('');
        el.innerHTML = section('In progress', jobs.active, 'No jobs in progress', 'Refresh to check for newly submitted jobs.')
            + (diagnostics ? panel(diagnostics) : '')
            + section('Recent history', jobs.history, 'No completed jobs available', view.historyHint)
            + `<p class="consol-history-note body-small text-muted">${esc(view.historyNote)}</p>`
            + (jobs.unreported.length ? panel(`<div class="state-degraded body-small">Some jobs have an unknown state.</div>${jobs.unreported.map(jobRow).join('')}`) : '')
            + deniedFooter(denied);
        if (focusedJob && el.querySelectorAll) {
            const target = Array.from(el.querySelectorAll('[data-action="consol-job"]')).find(button => button.dataset.jobId === focusedJob);
            if (target) target.focus();
        }
    }

    // ───────────────────────── job inspector ─────────────────────────

    // Sizes precede consolidation; the automatic follow-up has its own result.
    function advisoryItems(result) {
        const items = result && Array.isArray(result.bank_size_advisory) ? result.bank_size_advisory : [];
        return items.filter(item => item && typeof item === 'object' && typeof item.filename === 'string'
            && Number.isSafeInteger(item.utf8_bytes) && Number.isSafeInteger(item.max_size))
            .map(item => ({ filename: item.filename, utf8_bytes: item.utf8_bytes, max_size: item.max_size }));
    }

    function renderBankSizeAdvisory(result) {
        const rows = advisoryItems(result).map(item =>
            `<tr><td class="mono-data">${esc(item.filename)}</td><td class="num mono-data">${esc(String(item.utf8_bytes))}</td><td class="num mono-data">${esc(String(item.max_size))}</td></tr>`).join('');
        return rows
            ? `<div class="consol-size-advisory">${statusDot('warn', 'Files above the threshold before consolidation')}<p class="body-small">Check the automatic compaction result for the subsequent maintenance outcome.</p>${dataTable(['File', 'UTF-8 bytes', 'Advisory threshold'], rows)}</div>`
            : '';
    }

    // Result of a finished job as display-ready rows; null without a result.
    function resultView(result, diagnostic = null) {
        if (!result || typeof result !== 'object') return null;
        // Zero-notes short form: only when the run had zero notes.
        // A stop at the first batch leaves notes_processed at 0 with notes_total > 0
        // and must render its counters, never "nothing to do".
        if (Number(result.notes_total) === 0 && result.message) {
            return { nothing: String(result.message), rows: [], partial: '' };
        }
        const rows = [
            ['Files total', result.files_total],
            ['Files above threshold', result.files_over_limit],
            ['UTF-8 bytes before', result.total_size_before],
            ['UTF-8 bytes after', result.total_size_after],
            ['Preimage', result.preimage_id],
            ['Recovery required', result.recovery_required],
            ['Failed phase', result.failed_phase],
            ['Rollback outcome', result.rollback_outcome],
            ['Apply may have mutated', result.apply_may_have_mutated],
            ['Files applied before failure', result.files_applied_before_failure],
            ['Notes total', result.notes_total],
            ['Notes processed', result.notes_processed],
            ['Notes declared useless', result.notes_discarded_count],
            ['Notes deleted', result.notes_deleted],
            ['Notes remaining', result.notes_remaining],
            ['Failed batch', result.failed_batch],
            ['Failure reason', result.failure_reason],
            ['Bank files updated', result.bank_files_updated],
            ['Bank files created', result.bank_files_created],
            ['Bank files unchanged', result.bank_files_unchanged],
            ['Operations applied', result.operations_applied],
            ['Operations failed', result.operations_failed],
            ['Synthesis size', typeof result.synthesis_size === 'number' ? result.synthesis_size : undefined],
            ['LLM tokens used', result.llm_tokens_used],
            ['Batches', (typeof result.batches_completed === 'number' && typeof result.batches_total === 'number')
                ? `${result.batches_completed}/${result.batches_total}` : undefined],
            ['Duration (s)', result.duration_seconds],
        ].filter(([, v]) => v !== undefined && v !== null).map(([k, v]) => [k, String(v)]);
        let partial = '';
        const batches = batchCounts(result, diagnostic);
        if (batches.completed !== null && batches.total !== null && batches.completed < batches.total
            && partialRun(result, diagnostic)) {
            partial = `Partial completion: ${batches.completed} of ${batches.total} batches.`;
        }
        return { nothing: '', rows, partial };
    }

    function renderResultMetrics(result) {
        const view = resultView(result, jobDiagnostic({ result }));
        if (!view) return '';
        if (view.nothing) return `<div class="consol-nothing"><span class="micro-label">Nothing to do</span>${serverMessage(view.nothing)}</div>`;
        const cells = view.rows.map(([k, v]) => `<tr><th scope="row">${esc(k)}</th><td class="num mono">${esc(v)}</td></tr>`).join('');
        const partial = view.partial ? `<p class="consol-partial body-small">${esc(view.partial)}</p>` : '';
        return `<div class="table-scroll"><table class="data-table"><tbody>${cells}</tbody></table></div>${partial}`;
    }

    // The inspector body of one job for the React owner: only what renderJob()
    // shows, with the same derivations.
    function automaticTrigger(job) {
        const trigger = job.trigger;
        if (trigger?.kind !== 'note_threshold' || !Number.isSafeInteger(trigger.threshold) || trigger.threshold < 1
            || !Number.isSafeInteger(trigger.eligible_notes) || trigger.eligible_notes < 0) return null;
        return `Automatic consolidation · ${trigger.eligible_notes} eligible notes · threshold ${trigger.threshold} (${trigger.source === 'space' ? 'space override' : 'instance default'}).`;
    }

    function jobView(job) {
        if (!job || typeof job !== 'object') return { empty: true };
        if (job.status === 'not_found') return { notFound: true, status: job.status,
            message: typeof job.message === 'string' ? job.message : '' };
        const text = value => (value === undefined || value === null || value === '' ? '' : String(value));
        const active = ['running', 'queued'].includes(job.status);
        const auto = job.result && typeof job.result === 'object' && job.result.auto_compaction
            && typeof job.result.auto_compaction === 'object' ? job.result.auto_compaction : null;
        const selection = notesSelection(job);
        const consolidation = !job.kind || job.kind === 'consolidation';
        return {
            authors_title: AUTHORS_TITLE, authors: noteAuthors(job), authors_fallback: authorFallback(job, selection),
            status: text(job.status), space_id: text(job.space_id), job_id: text(job.job_id),
            consolidation,
            scope_title: selection.title, scope_label: selection.label,
            requested_by: text(job.requested_by), guarantee: guaranteeView(job.guarantee),
            automaticTrigger: automaticTrigger(job),
            stamps: consolidation ? receiptStamps(job) : [['Requested', job.requested_at || job.created_at], ['Queued', job.queued_at],
                ['Started', job.started_at], ['Updated', job.updated_at], ['Finished', job.finished_at]]
                .filter(pair => pair[1]).map(pair => [pair[0], String(pair[1])]),
            queue_position: Number(job.queue_position), error: text(job.error), message: text(job.message),
            tiles: job.kind === 'manual_compaction' && !active ? null : tilesView(job),
            result: resultView(job.result, jobDiagnostic(job)), advisory: advisoryItems(job.result),
            cause: stopCause(job),
            auto: auto ? {
                status: text(auto.status), recovery_required: auto.recovery_required === true,
                started_at: typeof auto.started_at === 'string' ? auto.started_at : '',
                finished_at: typeof auto.finished_at === 'string' ? auto.finished_at : '',
                reason: typeof (auto.failure_reason || auto.reason) === 'string' ? auto.failure_reason || auto.reason : '',
                preimage_id: typeof auto.preimage_id === 'string' ? auto.preimage_id : '',
                files: (Array.isArray(auto.files) ? auto.files : []).filter(f => f && typeof f.filename === 'string' && f.over_limit === true)
                    .map(f => ({ filename: f.filename, error: typeof f.error === 'string' ? f.error : '' })),
            } : null,
        };
    }

    function renderJob(job) {
        if (!job || typeof job !== 'object') return monoBlock('No job payload.');
        if (job.status === 'not_found') {
            const view = jobView(job);
            return `<div class="consol-job-notfound">${stateUnavailable('The job status could not be confirmed.')}
                <p>Status code: <code>${esc(view.status)}</code></p>${serverMessage(view.message)}</div>`;
        }
        const meta = [];
        meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">Space</span>${copyable(String(job.space_id || ''))}</div>`);
        const selection = notesSelection(job);
        if (!job.kind || job.kind === 'consolidation') {
            const authors = noteAuthors(job);
            const content = authors?.length
                ? `<ul aria-label="${AUTHORS_TITLE}">${authors.map(author => `<li>${esc(author.name)}</li>`).join('')}</ul>`
                : `<span class="consol-scope-label">${esc(authors ? 'No notes' : authorFallback(job, selection))}</span>`;
            meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">${AUTHORS_TITLE}</span>${content}</div>`);
        } else {
            meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">${esc(selection.title)}</span><span class="consol-scope-label">${esc(selection.label)}</span></div>`);
        }
        if (job.job_id) meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">Job</span>${copyable(String(job.job_id))}</div>`);
        if (job.requested_by) meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">Requested by</span><span class="mono-data">${esc(String(job.requested_by))}</span></div>`);
        const guarantee = guaranteeView(job.guarantee);
        const code = guarantee.unrecognizedCode ? ` <code>${esc(guarantee.unrecognizedCode)}</code>` : '';
        meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">Guarantee</span><span class="pill pill-neutral" title="${esc(guarantee.code)}">${esc(guarantee.label)}</span>${code} ${esc(guarantee.help)}</div>`);
        const consolidation = !job.kind || job.kind === 'consolidation';
        const stamps = consolidation ? receiptStamps(job)
            : [['Requested', job.requested_at], ['Queued', job.queued_at], ['Started', job.started_at], ['Finished', job.finished_at]]
                .filter(([, iso]) => iso);
        stamps.forEach(([label, iso]) => {
            meta.push(`<div class="consol-jobmeta-row"><span class="micro-label">${esc(label)}</span>${iso ? renderTimestamp(iso) : '—'}</div>`);
        });
        const qp = Number(job.queue_position);
        let posLine = '';
        if (qp === 1) posLine = statusDot('warn', 'Running');
        else if (qp >= 2) posLine = statusDot('warn', `Position ${qp} in queue`);
        let statusBlock = '';
        if (job.status === 'succeeded') statusBlock = renderResultMetrics(job.result) + renderBankSizeAdvisory(job.result) + renderAutoCompaction(job.result);
        else if (job.status === 'failed') statusBlock = `<div class="state state-error" role="alert">${icon('alert')}<div><div class="micro-label">Failed</div>${serverMessage(job.error)}</div></div>${renderResultMetrics(job.result)}${renderBankSizeAdvisory(job.result)}${renderAutoCompaction(job.result)}`;
        else if (job.message) statusBlock = serverMessage(job.message);
        return `<div class="consol-jobinspect">
            ${automaticTrigger(job) ? `<div class="state" role="status">${esc(automaticTrigger(job))}</div>` : ''}
            ${job.kind === 'manual_compaction' && !['running', 'queued'].includes(job.status) ? '' : progressTiles(job)}
            <div class="consol-jobmeta">${meta.join('')}${posLine ? `<div class="consol-jobmeta-row">${posLine}</div>` : ''}</div>
            ${stopCauseLine(stopCause(job))}
            ${statusBlock}
        </div>`;
    }

    function paintInspector(inspector, job) {
        if (!inspectorCurrent(inspector)) return;
        inspector.data = job;
        inspector.lastSuccess = new Date().toISOString();
        if (inspector.published) {
            inspector.stale = null; inspector.error = null;
            publish();
            return;
        }
        const focused = document.activeElement;
        const restoreFocus = focused && inspector.node.contains(focused) && focused.dataset;
        inspector.node.innerHTML = `<div id="consolJobFreshness" class="body-small text-muted">Last updated ${renderTimestamp(inspector.lastSuccess)}</div>${renderJob(job)}<button type="button" class="btn btn-secondary" data-action="consol-job-refresh">Refresh job</button>`;
        if (restoreFocus) Array.from(inspector.node.querySelectorAll('[data-action]')).find(button =>
            button.dataset.action === restoreFocus.action && button.dataset.value === restoreFocus.value)?.focus();
    }

    function paintJobStale(error) {
        const inspector = state.inspector;
        if (!inspectorCurrent(inspector)) return;
        if (inspector.published) {
            inspector.stale = { message: String(error && error.message || '') };
            publish();
            return;
        }
        const el = document.getElementById('consolJobFreshness');
        if (el) el.innerHTML = `${statusDot('warn', 'Job data is stale')} Last updated ${renderTimestamp(inspector.lastSuccess)}${serverMessage(error && error.message || '')}`;
    }

    async function readInspector(inspector, isCurrent) {
        inspector.manual = false;
        let data;
        try { data = await callTool('bank_consolidation_status', { job_id: inspector.id }); }
        catch (_) { data = { status: 'error', message: 'Request failed' }; }
        if (!isCurrent() || !inspectorCurrent(inspector)) return;
        if (!['running', 'queued', 'succeeded', 'failed', 'not_found'].includes(data && data.status)) {
            if (inspector.data) paintJobStale(data);
            else if (inspector.published) {
                inspector.error = { unavailable: !!(data && ['read_only', 'rate_limited', 'truncated'].includes(data.status)),
                    message: String(data && data.message || '') };
                publish();
            } else {
                const error = data && ['read_only', 'rate_limited', 'truncated'].includes(data.status)
                    ? stateUnavailable(data.message) : stateError({ title: 'Could not read job', message: data && data.message });
                inspector.node.innerHTML = error + '<button type="button" class="btn btn-secondary" data-action="consol-job-refresh">Refresh job</button>';
            }
            throw new Error(data && data.message || 'Job read failed');
        }
        paintInspector(inspector, data);
    }

    async function refreshInspector() {
        const inspector = state.inspector;
        if (!inspectorCurrent(inspector)) return;
        inspector.manual = true;
        await PortalRefresh.refresh().catch(() => {});
        // If the click arrived at the end of another cycle, read after it
        // settles. Never run a detail request alongside the previous cycle.
        if (inspectorCurrent(inspector) && inspector.manual) await PortalRefresh.refresh().catch(() => {});
    }

    async function inspectJob(jobId) {
        if (!jobId || !state.ctx || !sessionActive()) return;
        if (owned()) {
            const inspector = { id: jobId, op: beginModalOp(), published: true, open: true, data: null, lastSuccess: null, manual: true,
                stale: null, error: null, refreshUnavailable: !PortalRefresh.state().available };
            state.inspector = inspector;
            publish();
            if (!inspector.refreshUnavailable) await refreshInspector();
            return;
        }
        if (!PortalRefresh.state().available) {
            showModal('Consolidation job', stateUnavailable('Refresh unavailable. Sign out and sign in again.'));
            return;
        }
        const op = beginModalOp();
        showModal('Consolidation job', '<div id="consolJobSnapshot">' + stateLoading('Loading job status…') + '</div>');
        state.inspector = { id: jobId, op, node: document.getElementById('consolJobSnapshot'), data: null, lastSuccess: null, manual: true };
        await refreshInspector();
    }

    function modalOpen() {
        const m = document.getElementById('adminModal');
        return !!(m && m.style && m.style.display === 'flex');
    }

    // ───────────────────────── stale banks ─────────────────────────

    // The scan results of the published panel: the phase the legacy markup
    // would paint, then the last successful scan's rows.
    function staleView(scan) {
        if (!state.staleMode || !scan || scan.phase !== 'ok') return scan && state.staleMode ? scan : { phase: 'idle' };
        const d = state.staleData;
        return {
            phase: 'ok',
            scanned: String(typeof d.total_spaces === 'number' ? d.total_spaces : Array.isArray(d.scanned) ? d.scanned.length : '—'),
            scoped: !!state.scope, minNotes: String(d.min_notes), minAgeDays: String(d.min_age_days),
            rows: scopedItems(d.spaces).map(sp => ({
                space_id: String(sp.space_id || ''), notes: String(sp.live_notes_count ?? '—'),
                age: typeof sp.oldest_note_age_days === 'number' ? String(sp.oldest_note_age_days) : '—',
                oldest: typeof sp.oldest_note_timestamp === 'string' ? sp.oldest_note_timestamp : '',
            })),
            denied: scopedItems(d.denied_spaces).map(item => ({ space_id: String(item.space_id || ''), message: item.message ? String(item.message) : '' })),
        };
    }

    function setStaleScan(scan) {
        state.page.staleScan = scan;
        publish();
    }

    function renderStalePanel(epoch) {
        if (owned()) {
            if (state.staleMode && state.staleData) paintStale(state.staleData);
            else setStaleScan({ phase: 'idle' });
            return;
        }
        const el = document.getElementById('consolStale');
        if (!el) return;
        const t = state.thresholds;
        const controls = `
            <div class="panel-header"><h2>Notes to consolidate</h2>
                <button type="button" class="btn btn-secondary btn-sm" data-action="consol-stale-toggle" aria-expanded="true">Hide notes</button></div>
            <div class="consol-stale-controls">
                <div class="form-group">
                    <label class="form-label" for="consolStaleMinNotes">Min notes</label>
                    <input class="form-input mono" id="consolStaleMinNotes" type="number" min="1" step="1" value="${esc(String(t.minNotes))}">
                </div>
                <div class="form-group">
                    <label class="form-label" for="consolStaleMinAge">Min age (days)</label>
                    <input class="form-input mono" id="consolStaleMinAge" type="number" min="0" step="1" value="${esc(String(t.minAgeDays))}">
                </div>
                <button type="button" class="btn btn-primary" data-action="consol-stale-scan">Scan</button>
            </div>
            <div id="consolStaleResults"></div>`;
        el.innerHTML = state.staleMode ? panel(controls) : panel(`<div class="panel-header"><h2>Notes to consolidate</h2>
            <button type="button" class="btn btn-secondary btn-sm" data-action="consol-stale-toggle" aria-expanded="false">Find notes</button></div>
            <p class="body-small">Check for accumulated notes using minimum note count and age. This scan runs on demand.</p>`);
        if (state.staleMode && state.staleData) paintStale(state.staleData);
    }

    function staleRow(sp) {
        const sid = String(sp.space_id || '');
        const href = '#/spaces/' + encodeURIComponent(sid);
        const age = (typeof sp.oldest_note_age_days === 'number') ? String(sp.oldest_note_age_days) : '—';
        return `<tr>
            <td><a class="consol-space-name" href="${esc(href)}">${esc(sid)}</a></td>
            <td class="num mono">${esc(String(sp.live_notes_count ?? '—'))}</td>
            <td class="num mono">${esc(age)}</td>
            <td>${sp.oldest_note_timestamp ? renderTimestamp(sp.oldest_note_timestamp) : '<span class="text-faint">—</span>'}</td>
            <td class="actions"><button type="button" class="btn btn-secondary btn-sm" data-action="consol-stale-row" data-space="${esc(sid)}">Consolidate</button></td>
        </tr>`;
    }

    function paintStale(d) {
        if (owned()) {
            setStaleScan(d && d.status === 'ok' ? { phase: 'ok' }
                : { phase: 'error', title: "Couldn't scan stale banks", message: String(d && d.message || '') });
            return;
        }
        const el = document.getElementById('consolStaleResults');
        if (!el) return;
        if (!d || d.status !== 'ok') {
            el.innerHTML = stateError({ title: "Couldn't scan stale banks", message: d && d.message, retryAction: 'consol-stale-scan' });
            return;
        }
        const stale = scopedItems(d.spaces);
        const scanned = (typeof d.total_spaces === 'number') ? d.total_spaces : (Array.isArray(d.scanned) ? d.scanned.length : '—');
        const scanLine = `<p class="body-small consol-scan-line">Scanned ${esc(String(scanned))} accessible space(s)${state.scope ? '; showing this space only' : ''} at thresholds ≥ ${esc(String(d.min_notes))} notes, ≥ ${esc(String(d.min_age_days))} days.</p>`;
        let body;
        if (!stale.length) {
            body = scanLine + stateEmpty({ title: 'No stale banks', hint: `No stale banks at the current thresholds (≥ ${d.min_notes} notes, ≥ ${d.min_age_days} days).` });
        } else {
            const rows = stale.map(staleRow).join('');
            const table = dataTable(['Space', 'Notes', 'Oldest (days)', 'Oldest note', 'Actions'], rows);
            const allBtn = `<button type="button" class="btn btn-secondary btn-sm" data-action="consol-stale-all">Consolidate all stale</button>`;
            body = scanLine + `<div class="panel-header"><h3>${esc(String(stale.length))} matching space(s)</h3><div class="page-header-actions">${allBtn}</div></div>` + table;
        }
        el.innerHTML = body + deniedFooter(scopedItems(d.denied_spaces));
    }

    async function scanStale() {
        const notesEl = owned() ? null : document.getElementById('consolStaleMinNotes');
        const ageEl = owned() ? null : document.getElementById('consolStaleMinAge');
        let minNotes = parseInt(owned() ? state.page.draft.minNotes : notesEl && notesEl.value, 10);
        let minAge = parseInt(owned() ? state.page.draft.minAgeDays : ageEl && ageEl.value, 10);
        if (!Number.isFinite(minNotes) || minNotes < 1) minNotes = 1;
        if (!Number.isFinite(minAge) || minAge < 0) minAge = 0;
        state.thresholds = { minNotes, minAgeDays: minAge };
        const page = state.page;
        const resultsEl = page ? null : document.getElementById('consolStaleResults');
        if (page) { page.draft = { ...state.thresholds }; setStaleScan({ phase: 'loading' }); }
        if (resultsEl) resultsEl.innerHTML = stateLoading('Scanning stale banks…');
        const epoch = AdminRouter.epoch;
        const gen = ++_staleGen;
        const generation = currentSessionGeneration();
        // Drop out-of-order scans: only the latest scan may paint / set staleData.
        const stale = () => AdminRouter.epoch !== epoch || gen !== _staleGen || !sessionActive() || !sessionGenerationIsCurrent(generation);
        let data;
        try {
            data = await callTool('bank_stale_spaces', { min_notes: minNotes, min_age_days: minAge });
        } catch (e) {
            if (stale()) return;
            if (page) { if (state.page === page) setStaleScan({ phase: 'error', title: 'Scan failed', message: '' }); return; }
            if (resultsEl) resultsEl.innerHTML = stateError({ title: 'Scan failed', retryAction: 'consol-stale-scan' });
            return;
        }
        if (stale()) return;
        if (data && (data.status === 'truncated' || data.status === 'rate_limited' || data.status === 'read_only')) {
            if (page) { if (state.page === page) setStaleScan({ phase: 'unavailable', message: String(data.message || '') }); return; }
            if (resultsEl) resultsEl.innerHTML = stateUnavailable(data.message);
            return;
        }
        state.staleData = data;
        paintStale(data);
    }

    // Scan-BEFORE-confirm all-stale (§4.8 K5): re-scan, show the exact current
    // stale set in the confirmation, then submit ONLY that captured set — a
    // space that becomes stale after the operator confirmed is never swept in.
    async function startConsolidateAllStale() {
        const epoch = AdminRouter.epoch;
        const op = beginModalOp();
        // Drop if navigated away OR a newer modal replaced this all-stale flow.
        const stale = () => AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive();
        const title = 'Consolidate all stale';
        bulkModal(op, title, { phase: 'loading', message: 'Re-scanning stale banks…' }) || showModal(title, stateLoading('Re-scanning stale banks…'));
        let scan;
        try { scan = await callTool('bank_stale_spaces', { min_notes: state.thresholds.minNotes, min_age_days: state.thresholds.minAgeDays }); }
        catch (e) {
            if (stale()) return;
            bulkModal(op, title, { phase: 'error', message: 'Re-scan failed' }) || showModal(title, panel(stateError({ title: 'Re-scan failed' })));
            return;
        }
        if (stale()) return;
        // §5.0: branch on the typed status BEFORE deriving the captured set — a
        // sentinel or error scan must not fall through to a false "No stale banks".
        if (scan && (scan.status === 'truncated' || scan.status === 'rate_limited' || scan.status === 'read_only')) {
            bulkModal(op, title, { phase: 'unavailable', message: String(scan.message || '') }) || showModal(title, panel(stateUnavailable(scan.message)));
            return;
        }
        if (!scan || scan.status !== 'ok') {
            bulkModal(op, title, { phase: 'error', message: "Couldn't re-scan stale banks", detail: String(scan && scan.message || '') })
                || showModal(title, panel(stateError({ title: "Couldn't re-scan stale banks", message: scan && scan.message })));
            return;
        }
        state.staleData = scan;
        paintStale(scan);
        const captured = scopedItems(scan.spaces).map(s => String(s.space_id || '')).filter(Boolean);
        if (!captured.length) {
            bulkModal(op, title, { phase: 'empty', message: 'No stale banks to consolidate' }) || showModal(title, panel(stateEmpty({ title: 'No stale banks to consolidate' })));
            return;
        }
        const list = captured.map(s => `<li>${copyable(s)}</li>`).join('');
        const scopeCopy = hasManage()
            ? "All agents' live notes in every listed space will be consolidated."
            : 'Only your own live notes in every listed space will be consolidated.';
        // Opening the confirm modal advances the token; submitAllStale captures
        // the NEW token so its summary can't be closed by a stale continuation.
        const confirmOp = beginModalOp();
        const message = `Submit one consolidation job for each of the ${captured.length} listed spaces.`;
        if (bulkModal(confirmOp, 'Consolidate all stale banks', { phase: 'confirm', spaces: captured, scopeCopy,
            message,
            confirm: () => submitAllStale(captured, epoch, confirmOp) })) return;
        showModal('Consolidate all stale banks',
            `<p class="body-small">${esc(message)} ${scopeCopy}</p><ul class="consol-confirm-list">${list}</ul>`,
            // submitAllStale replaces this modal with the summary, so return false.
            'Consolidate all', async () => { await submitAllStale(captured, epoch, confirmOp); return false; });
    }

    // Sequential submission over the CAPTURED set — one lane per space, never
    // parallelized, never re-scanned; a 429 aborts with an honest partial
    // summary and no retry.
    async function submitAllStale(spaces, epoch, op) {
        const stale = () => AdminRouter.epoch !== epoch || !modalOpCurrent(op) || !sessionActive();
        const results = [];
        let aborted = false;
        for (const sid of spaces) {
            if (stale()) return;
            let data;
            const args = { space_id: sid };
            if (hasManage()) args.agent = '';
            try { data = await callTool('bank_consolidate', args); }
            catch (e) { results.push({ space_id: sid, status: 'error', message: 'request failed' }); continue; }
            if (data && data.status === 'rate_limited') {
                results.push({ space_id: sid, status: 'rate_limited', message: data.message });
                aborted = true;
                break;
            }
            results.push({ space_id: sid, status: data && data.status, message: data && data.message });
        }
        if (stale()) return;
        showAllStaleSummary(results, aborted, spaces.length, op);
        if (state.bulk && state.bulk.op === op) state.bulk.keepFor = state.renderSeq + 1;
        AdminRouter.refresh();
    }

    function showAllStaleSummary(results, aborted, totalPlanned, op) {
        if (bulkModal(op, 'Consolidate all stale', { phase: 'summary', aborted, planned: totalPlanned,
            results: results.map(r => {
                const status = String(r.status || 'unknown');
                return { space_id: String(r.space_id || ''), status, message: r.message ? String(r.message) : '',
                    severity: (status === 'running' || status === 'queued') ? 'ok' : (status === 'rate_limited' || status === 'error') ? 'error' : 'warn' };
            }) })) return;
        const rows = results.map(r => {
            const st = String(r.status || 'unknown');
            const sev = (st === 'running' || st === 'queued') ? 'ok' : (st === 'rate_limited' || st === 'error') ? 'error' : 'warn';
            // Render the verbatim server message per row (§5.0/§5(a)) — a
            // fail-closed refusal or 429 must show its real cause, not a bare row.
            const msg = r.message ? serverMessage(r.message) : '';
            return `<tr><td>${copyable(String(r.space_id || ''))}</td><td>${statusDot(sev, st)}</td><td>${msg}</td></tr>`;
        }).join('');
        const note = aborted
            ? `<p class="consol-partial body-small">Rate limited by the gateway — the batch was stopped after ${esc(String(results.length))} of ${esc(String(totalPlanned))} spaces. No automatic retry.</p>`
            : `<p class="body-small">Submitted ${esc(String(results.length))} consolidation(s). "running"/"queued" mean the job was accepted.</p>`;
        showModal('Consolidate all stale', `${note}<div class="table-scroll"><table class="data-table"><thead><tr><th scope="col">Space</th><th scope="col">Status</th><th scope="col">Message</th></tr></thead><tbody>${rows}</tbody></table></div>`);
    }

    // ───────────────────────── action registration ─────────────────────────

    registerAction('consol-picker', () => { if (sessionActive() && sessionGenerationIsCurrent(state.sessionGeneration)) openPicker(); });
    registerAction('consol-refresh', () => { void PortalRefresh.refresh().catch(() => {}); });
    registerAction('consol-job', (d) => { if (d.jobId) inspectJob(d.jobId); });
    registerAction('consol-job-refresh', () => refreshInspector());
    registerAction('consol-stale-toggle', () => {
        const activating = !state.staleMode;
        state.staleMode = activating;
        // §5.5: never carry a prior activation's results into a fresh one — drop
        // the cache so renderStalePanel shows an empty panel, then scan with a
        // visible loading phase. Deactivating just hides the panel.
        if (activating) state.staleData = null;
        else _staleGen += 1; // A late scan must not repaint or refill the collapsed panel.
        renderStalePanel(AdminRouter.epoch);
        if (activating) scanStale();
    });
    registerAction('consol-stale-scan', () => scanStale());
    registerAction('consol-stale-row', (d) => {
        const spaces = scopedItems(state.staleData && state.staleData.spaces);
        if (spaces.some(space => space.space_id === d.space)) openPicker(d.space, spaces);
    });
    registerAction('consol-stale-all', () => startConsolidateAllStale());

    // Pure presentation only: Home owns its own bounded reads and snapshots.
    globalThis.PortalJobView = Object.freeze({ collectJobs, progressBar, progressTiles, renderJob, tilesView, jobView, scopeLabel,
        guaranteeView, queueGuarantees });
    AdminViews.register('consolidation', render);
})();
