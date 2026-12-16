/**
 * Spaces inventory (§5.3, v1.5.2): one aggregate inventory and queues load.
 * Consolidation activity refreshes only for painted, known-active spaces.
 * Creation/recovery contracts and real-anchor navigation remain unchanged;
 * Create space is one DS dialog drawn by the React entry (#1876).
 */
(function () {
    const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
    const MAX_DESCRIPTION = 500;
    const MAX_RULES = 50000;
    const LIVE_REFRESH_MS = 60000;
    let _epoch = -1;
    let _identity = {};
    let _sessionGeneration = -1;
    let _spacesData = null;
    let _lanesById = null;
    let _query = '';
    let _liveTimer = null;
    let _pending = null;
    let _tableSeq = 0;
    let _updatedAt = null;
    let _queueError = false;
    let _liveStopped = false;
    let _queueDenied = [];

    function _isAdmin(identity) {
        return !!(identity && Array.isArray(identity.permissions) && identity.permissions.includes('admin'));
    }

    // #3814: in a signed-in session, a deployment operator or a manager of the session's tenant creates a
    // shared space. On this line the session read reports both as `tenant_admin` (a manager membership, or a
    // current operator who is a member); the server decides every request.
    function _hasManage(identity) {
        if (!identity || !Array.isArray(identity.permissions)) return false;
        return (identity.auth_mode === 'browser'
                && (identity.operator_scope === 'deployment_operator' || identity.tenant_admin === true))
            || identity.auth_type === 'bootstrap' || identity.permissions.includes('manage') || _isAdmin(identity);
    }

    // #2878: a local deployment (HIVEMIND_AUTH=off) has no manager and no permission entry, and every
    // local caller may create a common space (AUTH_LOCAL_NONE_V170, capability matrix). The deployment
    // context comes from the server's entry document; the server still decides every request.
    function _localDeployment() {
        return typeof deploymentIsLocal === 'function' && deploymentIsLocal();
    }

    function _canCreate(identity) {
        return _localDeployment() || _hasManage(identity);
    }

    // #2915: a local caller (HIVEMIND_AUTH=off) has no permission entry. Its profile admits its own
    // notes and every agent's on a common space, as on the Dashboard (views-dashboard.js) and in the
    // consolidation launcher; the presentation hint never authorizes a call.
    function _localConsolidation(identity) {
        return identity?.caller_kind === 'local_declared' && typeof toolCapabilityHint === 'function'
            && toolCapabilityHint('mid_consolidate', identity).available === true;
    }

    function _canConsolidate(identity, space) {
        if (identity?.caller_kind === 'local_declared') return _localConsolidation(identity);
        // Human maintenance is manage-only on this space; the session's
        // global read descriptor and operator status grant no memory rights.
        if (identity?.auth_mode === 'browser') {
            return Array.isArray(space?.session_actions) && space.session_actions.includes('manage');
        }
        const permissions = identity && Array.isArray(identity.permissions) ? identity.permissions : [];
        return permissions.some(permission => ['write', 'manage', 'admin'].includes(permission));
    }

    function _selectableIds() {
        return _shownSpaces().filter(space => _canConsolidate(_identity, space)).map(space => space.space_id);
    }

    function _liveIdentity() {
        return (typeof _ctx === 'function' && _ctx().identity) || {};
    }

    function _current(epoch, generation = _sessionGeneration) {
        return AdminRouter.epoch === epoch && sessionGenerationIsCurrent(generation);
    }

    function _clearLive() {
        if (_liveTimer !== null) clearTimeout(_liveTimer);
        _liveTimer = null;
    }

    function _laneActive(lane) {
        return !!(lane && (lane.running_job || (typeof lane.queued_count === 'number' && lane.queued_count > 0)));
    }

    function _scheduleLive(epoch) {
        if (_liveStopped) { _clearLive(); return; }
        const rows = _shownSpaces();
        if (!_current(epoch) || (!_refreshOwed && !rows.some(s => _laneActive(_lanesById && _lanesById[s.space_id])))) {
            _clearLive();
            return;
        }
        // Search changes the IDs read at the tick, not its existing deadline.
        if (_liveTimer !== null) return;
        const generation = _sessionGeneration;
        _liveTimer = setTimeout(() => {
            _liveTimer = null;
            if (!_current(epoch, generation)) return;
            if (document.hidden) { _scheduleLive(epoch); return; }
            _refreshActivity(epoch);
        }, LIVE_REFRESH_MS);
    }

    function _idCellHtml(id) {
        const href = `#/spaces/${encodeURIComponent(id)}`;
        const payload = esc(JSON.stringify(id));
        return `<a href="${esc(href)}" class="spaces-id-link">${esc(id)}</a>
            <button type="button" class="copy-btn" data-action="copy-value" data-value="${payload}" aria-label="Copy ${esc(id)}">${icon('copy')}</button>`;
    }

    function _terminalJobs(lane) {
        const jobs = lane && Array.isArray(lane.latest_jobs) ? lane.latest_jobs : [];
        const activeIds = new Set([
            lane && lane.running_job && lane.running_job.job_id,
            ...(lane && Array.isArray(lane.queued_jobs) ? lane.queued_jobs.map(j => j && j.job_id) : []),
            ...(lane && Array.isArray(lane.queued_job_ids) ? lane.queued_job_ids : []),
        ].filter(Boolean));
        return jobs.filter(j => j && ['succeeded', 'failed'].includes(j.status) && !activeIds.has(j.job_id));
    }

    function _latestFinished(lane) {
        const seen = new Set();
        return _terminalJobs(lane).filter(j => typeof j.finished_at === 'string' && Number.isFinite(Date.parse(j.finished_at)))
            .slice().sort((a, b) => Date.parse(b.finished_at) - Date.parse(a.finished_at))
            .filter(j => { if (j.job_id && seen.has(j.job_id)) return false; if (j.job_id) seen.add(j.job_id); return true; })[0] || null;
    }

    function _number(value) {
        return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
    }

    function _progressText(progress) {
        if (!progress) return '';
        const done = _number(progress.notes_done);
        const total = _number(progress.notes_total);
        if (done !== null && total !== null) return `${done} / ${total} notes`;
        if (done !== null) return `${done} notes processed`;
        const batches = _number(progress.batches_done);
        const batchTotal = _number(progress.batches_total);
        if (batches !== null && batchTotal !== null) return `${batches} / ${batchTotal} batches`;
        return progress.phase ? String(progress.phase) : '';
    }

    function _partialResult(job) {
        const result = job && job.result;
        return !!(result && (result.status === 'partial' || result.partial === true
            || (Number.isFinite(result.batches_completed) && Number.isFinite(result.batches_total)
                && result.batches_completed < result.batches_total)));
    }

    // One activity decision for both presentations (#1197): the legacy cell
    // markup below and the React entry's snapshot read this model.
    function _activityModel(lane) {
        if (!lane) return { severity: 'neutral', label: 'Unavailable' };
        const queue = _number(lane.queued_count);
        const job = lane.running_job;
        if (job || (queue !== null && queue > 0)) {
            const label = job ? (job.status === 'running' ? 'Running' : 'Status unavailable') : 'Queued';
            const progress = job ? _progressText(job.progress) : '';
            const firstQueued = Array.isArray(lane.queued_jobs) ? lane.queued_jobs[0] : null;
            const scope = (job || firstQueued || {}).scope_label;
            const meta = [scope, queue === null ? 'Queue unavailable' : queue > 0 ? `${queue} queued` : ''].filter(Boolean);
            return { severity: 'warn', label, progress, meta, layout: 'active' };
        }
        const terminals = _terminalJobs(lane);
        // Redacted jobs have no date: keep the queue's newest-first order,
        // exactly like the server classifier, without hiding newer own results.
        if (terminals[0]?.redacted) return { severity: 'neutral', label: 'Unavailable' };
        const latest = terminals.some(job => job.redacted) ? terminals[0] : _latestFinished(lane);
        if (latest && typeof latest.finished_at === 'string' && Number.isFinite(Date.parse(latest.finished_at))) {
            const partial = _partialResult(latest);
            const label = partial ? 'Partial' : latest.status === 'succeeded' ? 'Completed' : 'Failed';
            return { severity: partial ? 'warn' : latest.status === 'succeeded' ? 'ok' : 'error', label, finishedAt: latest.finished_at, layout: 'dated' };
        }
        const undated = _terminalJobs(lane)[0];
        if (undated) {
            const partial = _partialResult(undated);
            const label = partial ? 'Partial result' : undated.status === 'failed' ? 'Failed result' : 'Completed result';
            return { severity: partial ? 'warn' : undated.status === 'failed' ? 'error' : 'neutral', label, meta: ['Result date unavailable'], layout: 'undated' };
        }
        if (lane.lane_state === 'failed') return { severity: 'error', label: 'Last run failed' };
        return { severity: 'neutral', label: lane.lane_state === 'idle' && queue === 0 ? 'No recent history' : 'Unavailable' };
    }

    function _activityHtml(lane) {
        const model = _activityModel(lane);
        const dot = statusDot(model.severity, model.label);
        if (model.layout === 'active') {
            return `${dot}${model.progress ? ` <span>${esc(model.progress)}</span>` : ''}
                <span class="spaces-activity-meta">${model.meta.map(esc).join(' · ')}</span>`;
        }
        if (model.layout === 'dated') {
            return `${dot}
                <span class="spaces-activity-meta">${renderTimestamp(model.finishedAt)}</span>`;
        }
        if (model.layout === 'undated') return `${dot}<span class="spaces-activity-meta">${esc(model.meta[0])}</span>`;
        return dot;
    }

    // Read-only sessions (#598, §17.8) have no Consolidation route.
    function _readOnly() {
        return typeof portalSessionIsReadOnly === 'function' && portalSessionIsReadOnly(_identity);
    }

    // #1197: in the React entry the shell owns the complete presentation. This
    // controller keeps every read, timer, guard and action, and publishes a
    // copied, frozen snapshot instead of painting.
    let _mount = null;
    let _refreshing = false;
    function _external() {
        return typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.spacesView?.external() === true;
    }

    function _deepFreeze(value) {
        if (value && typeof value === 'object') { Object.values(value).forEach(_deepFreeze); Object.freeze(value); }
        return value;
    }

    // #1429: the React entry reads the inventory one server page at a time,
    // with the server's search, status filter and sort. The legacy entry keeps
    // its single aggregate read (_loadTable) and client-side search.
    const PAGE_SIZE = 50;
    const SEARCH_DEBOUNCE_MS = 250;
    // #2942: a first page refused with cursor_invalid was read while the inventory changed (right after a
    // creation, the catalog publishes the new space during the read). It is read again after each pause,
    // so at most twice; a refusal that persists is then shown as before.
    const FIRST_PAGE_RETRY_MS = [250, 1000];
    // #2810: the removed owner label is no longer a sort, filter or search key.
    const SORTS = ['name', 'created_at', 'last_consolidation', 'short', 'mid', 'long'];
    // All ordering/filter observations use the same server catalog contract.
    const STATUSES = ['running', 'queued', 'failed', 'partial', 'completed', 'no_recent_history', 'unavailable'];
    let _list = null;
    let _allTotal = null;
    let _listSeq = 0;
    let _listQuery = '';
    let _listLoading = false;
    let _pageRequest = null;
    let _pageError = '';
    let _listNotice = '';
    let _matchNone = false;
    let _statuses = [];
    let _statusRead = null;
    let _statusError = false;
    let _sort = 'name';
    let _order = 'asc';
    let _searchTimer = null;
    // #1446: bulk consolidation (React path only). The selection holds loaded
    // rows' IDs; a new list (search, filter, sort, Refresh) clears it. A batch
    // sends one bank_consolidate per space, in display order, one at a time.
    const BATCH_MAX = 50;
    let _selected = [];
    let _batch = null;
    // Bumped when a batch ends: a live queue read started before then is
    // dropped and read again, so it cannot hide the jobs the batch started.
    // That read stays owed until a fresh answer arrives: the 60 s refresh
    // keeps retrying it after a failed read, and a hidden tab runs it when shown.
    let _queueGeneration = 0;
    let _refreshOwed = false;

    function _shownSpaces() {
        if (!_external()) return _computeRows();
        return _list ? _list.rows : [];
    }

    // #2810: "Created by" of a common space, output only: never searched, sorted or filtered.
const _CREATED_BY_SOURCES = ['recorded', 'legacy_owner', 'restored', 'default'];
function _createdByModel(value) {
    if (!value || typeof value !== 'object' || !_CREATED_BY_SOURCES.includes(value.source)) return null;
    const name = typeof value.name === 'string' && value.name.trim() ? value.name.trim() : '';
    return { source: value.source, kind: typeof value.kind === 'string' ? value.kind : '', name };
}

function _longModel(long) {
        if (!long || typeof long !== 'object') return { state: 'unavailable', asOf: '' };
        const asOf = typeof long.observed_at === 'string' ? long.observed_at : typeof long.as_of === 'string' ? long.as_of : '';
        if (long.freshness === 'stale') return { state: 'unknown', asOf };
        if (long.state === 'known' && _number(long.documents) !== null) return { state: 'known', documents: long.documents, asOf };
        return { state: ['not_connected', 'unknown'].includes(long.state) ? long.state : 'unavailable', asOf };
    }

    // A queue read reports progress as text; the compact bar needs a ratio.
    function _progressPercent(lane) {
        const progress = lane && lane.running_job && lane.running_job.progress;
        if (!progress) return null;
        const pairs = [[progress.notes_done, progress.notes_total], [progress.batches_done, progress.batches_total]];
        for (const [done, total] of pairs) {
            if (_number(done) !== null && _number(total) !== null && total > 0) return Math.min(100, Math.round(done / total * 100));
        }
        return null;
    }

    function _clearSearchTimer() {
        if (_searchTimer !== null) clearTimeout(_searchTimer);
        _searchTimer = null;
    }

    async function _loadPage(reset, retry = 0) {
        if (!_external() || !_current(_epoch)) return;
        if (reset) _listSeq += 1;
        else if (_pageRequest || _listLoading || !_list || !_list.cursor || _pageError) return;
        const seq = _listSeq, epoch = _epoch, generation = _sessionGeneration;
        const request = {};
        _pageRequest = request;
        const args = { limit: PAGE_SIZE, query: _listQuery, sort: _sort, order: _order, include_counts: true, include_long: true, match_none: _matchNone };
        args.statuses = _statuses.slice();
        const criteria = JSON.stringify([args.query, args.statuses.slice().sort(), args.sort, args.order, args.match_none]);
        if (reset) {
            // Only a same-criteria refresh may retain usable rows. A pending
            // or failed predicate/sort change must not leave old selectable data.
            if (_list && _list.criteria !== criteria) {
                _list = null; _spacesData = null; _lanesById = null;
            }
            _listLoading = true;
            _pageError = '';
            _selected = [];
            _statusRead = null;
            _statusError = false;
            // A live queue read of the previous list no longer blocks the new
            // list's refresh; its answer is dropped by generation.
            _pending = null;
            _setRefreshing(true);
        } else {
            args.cursor = _list.cursor;
            _publish();
        }
        const stale = () => _pageRequest !== request || seq !== _listSeq || !_current(epoch, generation);
        const resp = await callTool('space_list', args).catch(() => ({ status: 'error', message: 'Request failed' }));
        if (stale()) return;
        if (!resp || resp.status !== 'ok' || !Array.isArray(resp.spaces)) {
            _pageRequest = null;
            if (!reset && resp && resp.code === 'cursor_invalid') {
                _listNotice = args.statuses
                    ? 'Counts and statuses are kept for 60 s, so the list restarted from the top with fresh values.'
                    : 'The list changed while loading more spaces, so it restarted from the top.';
                _loadPage(true);
                return;
            }
            if (reset && resp && resp.code === 'cursor_invalid' && retry < FIRST_PAGE_RETRY_MS.length) {
                // Still loading: the pause keeps the reset's state, and any newer list or route drops it.
                setTimeout(() => { if (seq === _listSeq && _current(epoch, generation)) _loadPage(true, retry + 1); },
                    FIRST_PAGE_RETRY_MS[retry]);
                return;
            }
            if (reset) {
                _listLoading = false;
                if (resp && ['cursor_invalid', 'access_denied', 'permission_denied'].includes(resp.code)) {
                    _list = null; _allTotal = null; _lanesById = null;
                }
                if (_list) {
                    _list.accessUnconfirmed = true;
                    _listNotice = String(resp?.message || 'Refresh failed — showing previous results.');
                    _queueError = true;
                } else _spacesData = resp || { status: 'error', message: 'Request failed' };
                _setRefreshing(false);
            } else {
                _pageError = String(resp && resp.message || 'Request failed');
                _publish();
            }
            return;
        }
        // A live inventory can shift between pages: never show a space twice.
        const loaded = new Set(reset ? [] : _list.rows.map(space => space.space_id));
        const fresh = [];
        resp.spaces.forEach(space => {
            if (!space || typeof space.space_id !== 'string' || loaded.has(space.space_id)) return;
            loaded.add(space.space_id);
            fresh.push(space);
        });
        const pageIds = fresh.map(space => space.space_id);
        if (stale()) return;
        _pageRequest = null;
        const rows = (reset ? [] : _list.rows).concat(fresh);
        _list = {
            id: seq,
            criteria,
            rows,
            accessUnconfirmed: !reset && _list.accessUnconfirmed,
            total: _number(resp.total) ?? rows.length,
            cursor: typeof resp.next_cursor === 'string' && resp.next_cursor ? resp.next_cursor : null,
            statusOptions: reset || !_list ? (Array.isArray(resp.status_options) ? resp.status_options : null) : _list.statusOptions,
        };
        _spacesData = { status: 'ok', spaces: rows };
        if (!_listQuery && !_statuses.length && !_matchNone) _allTotal = _list.total;
        if (reset) {
            _listLoading = false;
            _queueDenied = _queueDenied.filter(d => pageIds.includes(d.space_id));
        }
        _applyQueues({ status: 'ok', lanes: fresh.map(space => space.consolidation).filter(Boolean) }, pageIds);
        if (reset) _setRefreshing(false);
        else _publish();
        _scheduleLive(epoch);
    }

    // Facets arrive with the rows; opening a filter never reads inventory again.
    function _loadStatusOptions() { _publish(); }

    function _statusCounts() {
        const options = _list && Array.isArray(_list.statusOptions) ? _list.statusOptions : null;
        if (!options) return null;
        const counts = {};
        options.forEach(o => { if (o && STATUSES.includes(o.status) && _number(o.count) !== null) counts[o.status] = o.count; });
        return counts;
    }

    // Search, filter, sort and Refresh start a new list from the first page,
    // with the search as typed even if its pause has not elapsed.
    function _restart() {
        _clearSearchTimer();
        _listNotice = '';
        _listQuery = _query.trim();
        _loadPage(true);
    }

    // "All agents" follows the launcher's rule: manage or admin permission.
    function _canManageScope(identity, ids = _selected) {
        if (identity?.caller_kind === 'local_declared') return _localConsolidation(identity);
        if (identity?.auth_mode === 'browser') {
            const selectable = new Set(_selectableIds());
            return ids.length > 0 && ids.every(id => selectable.has(id));
        }
        const permissions = identity && Array.isArray(identity.permissions) ? identity.permissions : [];
        return permissions.includes('manage') || permissions.includes('admin');
    }


    function _setOutcome(batch, id, outcome, message = '') {
        batch.results[id] = { outcome, message: String(message || '') };
        _publish();
    }

    async function _runBatch() {
        const batch = _batch;
        if (!batch || batch.phase !== 'confirm' || !_current(_epoch)) return;
        const agent = typeof _identity.client_name === 'string' ? _identity.client_name : '';
        const loaded = new Set(_selectableIds());
        const targets = batch.ids.filter(id => SPACE_ID_RE.test(id) && loaded.has(id));
        if (targets.length !== batch.ids.length || !targets.length || targets.length > BATCH_MAX) {
            batch.error = 'The list changed. Close this dialog and select the spaces again.';
            _publish();
            return;
        }
        if (!['mine', 'all'].includes(batch.scope) || (batch.scope === 'all' && !_canManageScope(_identity, targets))
            || (batch.scope === 'mine' && (_identity.auth_mode === 'browser' || !agent.trim()))) {
            batch.error = 'Choose a permitted scope. My notes requires your agent identity.';
            _publish();
            return;
        }
        const epoch = _epoch, generation = _sessionGeneration;
        const live = () => _current(epoch, generation) && _batch === batch;
        batch.phase = 'running';
        batch.error = '';
        batch.results = {};
        targets.forEach(id => { batch.results[id] = { outcome: 'pending', message: '' }; });
        _publish();
        const outcome = await runConsolidationBatch({ ids: targets, agent: batch.scope === 'all' ? '' : agent,
            current: live, result: (id, outcome, message) => _setOutcome(batch, id, outcome, message),
            queues: _applyQueues });
        if (!live()) return;
        if (outcome.error) {
            batch.phase = 'confirm'; batch.results = {}; batch.error = outcome.error; _publish(); return;
        }
        batch.phase = 'done';
        _selected = _selected.filter(id => !targets.includes(id));
        _queueGeneration += 1;
        _refreshOwed = true;
        _publish();
        // Show the new jobs in the Consolidation column and keep them live.
        _refreshActivity(epoch, true);
    }

    function _publish() {
        if (!_external() || !_mount?.isConnected || !_current(_epoch)) return false;
        const status = !_spacesData ? 'loading' : _spacesData.status === 'ok' ? 'ok' : 'error';
        const rows = status === 'ok' ? _shownSpaces() : [];
        const loadedIds = rows.filter(space => _canConsolidate(_identity, space)).map(space => space.space_id);
        // Only currently eligible loaded rows stay selected, in display order.
        _selected = loadedIds.filter(id => _selected.includes(id));
        const snapshot = _deepFreeze(JSON.parse(JSON.stringify({
            status,
            message: status === 'error' ? String(_spacesData.message || '') : '',
            query: _query,
            listQuery: _listQuery,
            listId: _list ? _list.id : 0,
            allTotal: _allTotal,
            total: _list ? _list.total : null,
            loaded: rows.length,
            hasMore: !!(_list && _list.cursor),
            loadingMore: !!(_pageRequest && !_listLoading),
            resetting: _listLoading,
            pageError: _pageError,
            notice: _listNotice,
            matchNone: _matchNone,
            statuses: _statuses,
            statusCounts: _statusCounts(),
            statusCountsLoading: !!_statusRead,
            statusCountsError: _statusError,
            sort: _sort,
            order: _order,
            browserSession: _identity.auth_mode === 'browser',
            rows: rows.map(space => {
                const lane = _lanesById && _lanesById[space.space_id];
                return {
                    id: String(space.space_id),
                    name: String(space.display_name || space.space_id),
                    canConsolidate: _canConsolidate(_identity, space),
                    // An activity poll keeps the existing rights until it answers, like the row controls.
                    sessionActions: _listLoading || _list?.accessUnconfirmed ? undefined : space.session_actions,
                    metadataUnavailable: space.catalog_freshness === 'unknown' && !space.observed_at,
                    description: String(space.description || ''),
                    notes: _number(space.live_notes_count),
                    files: _number(space.bank_files_count),
                    vault: _longModel(space.vault),
                    long: _longModel(space.long),
                    createdAt: typeof space.created_at === 'string' ? space.created_at : '',
                    createdBy: _createdByModel(space.created_by),
                    lastConsolidation: typeof space.last_consolidation === 'string' ? space.last_consolidation : '',
                    activity: _activityModel(lane),
                    percent: _progressPercent(lane),
                };
            }),
            canCreate: _canCreate(_identity),
            canConsolidate: loadedIds.length > 0,
            selectableCount: loadedIds.length,
            canChooseMine: _identity.auth_mode !== 'browser',
            readOnly: _readOnly(),
            refreshing: _refreshing || _listLoading,
            updatedAt: _updatedAt,
            queueError: _queueError,
            liveStopped: _liveStopped,
            denied: _queueDenied.map(d => ({ spaceId: String(d && d.space_id || ''), message: String(d && d.message || 'Access denied') })),
            selected: _selected,
            batchMax: BATCH_MAX,
            canManage: _canManageScope(_identity, _batch ? _batch.ids : _selected),
            batch: _batch ? {
                phase: _batch.phase,
                scope: _batch.scope,
                error: _batch.error,
                items: _batch.ids.map(id => ({ id, outcome: _batch.results[id]?.outcome || 'pending', message: _batch.results[id]?.message || '' })),
            } : null,
            create: _create ? {
                id: _create.id,
                browser: _create.identity.auth_mode === 'browser',
                local: _localDeployment(),
                phase: _create.phase,
                idError: _create.idError,
                error: _create.error,
                recovery: _create.recovery,
                attempt: _create.attempt ? _attemptSummary(_create.attempt) : null,
                created: _create.created ? { spaceId: _create.attempt.space_id, shortDone: _create.shortDone,
                    results: _create.grants.map(grant => ({ name: grant.name, status: grant.status, error: grant.error })) } : null,
                // #2118: importing a complete archive as a new space is an operator capability (server re-checks).
                canImport: typeof identityIsOperator === 'function' && identityIsOperator(_create.identity),
                limits: { description: MAX_DESCRIPTION, rules: MAX_RULES },
                ontology: { catalog: _create.catalog, selected: _create.selected, data: _create.data, custom: _create.custom, busy: _create.busy,
                    error: _create.ontologyError, catalogOpen: _create.catalogOpen, preview: _create.preview, revision: _create.revision },
            } : null,
        })));
        const epoch = _epoch, generation = _sessionGeneration, mount = _mount;
        const live = () => _current(epoch, generation) && _mount === mount;
        HivemindLegacyHost.spacesView.publish({
            mount, snapshot,
            // The server searches; typing waits for a pause before reading.
            search(value) {
                if (!live()) return;
                _query = String(value ?? '').slice(0, 256);
                _clearSearchTimer();
                _publish();
                _searchTimer = setTimeout(() => {
                    _searchTimer = null;
                    if (live() && _query.trim() !== _listQuery) _restart();
                }, SEARCH_DEBOUNCE_MS);
            },
            setStatuses(values) {
                if (!live() || !Array.isArray(values)) return;
                const statuses = STATUSES.filter(status => values.includes(status));
                if (statuses.length === _statuses.length && statuses.every(status => _statuses.includes(status))) return;
                _statuses = statuses;
                _restart();
            },
            // Statuses and match-none together, one restart (the FilterBar edits both).
            setFilters(statusValues, matchNone = false) {
                if (!live() || !Array.isArray(statusValues)) return;
                const statuses = STATUSES.filter(status => statusValues.includes(status));
                const same = (a, b) => a.length === b.length && a.every(value => b.includes(value));
                if (same(statuses, _statuses) && _matchNone === matchNone) return;
                _matchNone = matchNone;
                _statuses = statuses;
                _restart();
            },
            loadStatusOptions() { if (live()) _loadStatusOptions(); },
            setSort(sort) {
                if (!live() || !SORTS.includes(sort)) return;
                _order = _sort === sort && _order === 'asc' ? 'desc' : 'asc';
                _sort = sort;
                _restart();
            },
            loadMore() { if (live()) _loadPage(false); },
            retryMore() {
                if (!live() || !_pageError) return;
                _pageError = '';
                _loadPage(false);
            },
            select(id, on) {
                if (!live() || _batch || !_selectableIds().includes(id)) return;
                const next = new Set(_selected);
                if (on) next.add(id); else next.delete(id);
                _selected = loadedIds.filter(item => next.has(item));
                _publish();
            },
            selectAll(on) {
                if (!live() || _batch) return;
                _selected = on ? _selectableIds() : [];
                _publish();
            },
            openBatch() {
                const selectable = new Set(_selectableIds());
                if (!live() || _batch || !_selected.length || _selected.length > BATCH_MAX
                    || _selected.some(id => !selectable.has(id))) return;
                _batch = { phase: 'confirm', ids: _selected.slice(), scope: _identity.auth_mode === 'browser' ? 'all' : 'mine', error: '', results: {} };
                _publish();
            },
            setBatchScope(scope) {
                if (!live() || !_batch || _batch.phase !== 'confirm' || !['mine', 'all'].includes(scope)
                    || (scope === 'mine' && _identity.auth_mode === 'browser')) return;
                _batch.scope = scope;
                _batch.error = '';
                _publish();
            },
            runBatch() { if (live()) void _runBatch(); },
            // A batch in progress finishes its current request first.
            closeBatch() {
                if (!live() || !_batch || _batch.phase === 'running') return;
                _batch = null;
                _publish();
            },
            // #1876: every call names the dialog it belongs to; a request in flight finishes first.
            // #2118: `imported` closes a wizard whose archive import was accepted, so the list shows the new space.
            closeCreate(id, imported = false) {
                if (!live() || !_create || _create.id !== id || _create.phase === 'pending') return;
                const created = _create.created;
                _create = null;
                _publish();
                if (created) _forgetCreateSetup();
                if (created || imported === true) AdminRouter.refresh();
            },
            submitCreate(id, values, writeGrant) {
                if (live() && _create && _create.id === id) void _submitCreate(_create, values, writeGrant);
            },
            retryCreate(id, writeGrant) {
                if (live() && _create && _create.id === id) void _retryCreate(_create, writeGrant);
            },
        });
        return true;
    }

    function _tableRowsHtml(rows) {
        return rows.map(space => `<tr>
            <td data-label="Space"><div class="spaces-identity">${_idCellHtml(space.space_id)}</div>
                <p class="spaces-description" title="${esc(space.description || '')}">${esc(space.catalog_freshness === 'unknown' && !space.observed_at ? 'Space details unavailable' : space.description || 'No description')}</p>
</td>
            <td data-label="Memory"><div class="spaces-memory">
                <span class="spaces-memory-line">${esc(String(_number(space.live_notes_count) ?? '—'))} notes <span class="text-faint">SHORT</span></span>
                <span class="spaces-memory-line">${esc(String(_number(space.bank_files_count) ?? '—'))} bank files <span class="text-faint">MID</span></span></div></td>
            <td data-label="Consolidation" class="spaces-activity-cell" data-space="${esc(space.space_id)}">
                ${_readOnly()
                    ? `<span class="spaces-activity-link">${_activityHtml(_lanesById && _lanesById[space.space_id])}</span>`
                    : `<a class="spaces-activity-link" href="${esc('#/consolidation/' + encodeURIComponent(space.space_id))}">${_activityHtml(_lanesById && _lanesById[space.space_id])}</a>`}
                ${_canConsolidate(_identity) ? `<button type="button" class="btn btn-secondary btn-sm" data-action="spaces-start-consolidation" data-space="${esc(space.space_id)}">Start a consolidation</button>` : ''}</td>
        </tr>`).join('');
    }

    function _computeRows() {
        const spaces = _spacesData && Array.isArray(_spacesData.spaces) ? _spacesData.spaces : [];
        const query = _query.trim().toLocaleLowerCase();
        return spaces.filter(s => [s.space_id, s.description].some(v => String(v || '').toLocaleLowerCase().includes(query)))
            .slice().sort((a, b) => String(a.space_id).localeCompare(String(b.space_id), 'en'));
    }

    function _renderToolbar() {
        const el = document.getElementById('spacesToolbar');
        if (!el || _external()) return;
        el.innerHTML = `<div class="spaces-search"><label for="spacesSearch" class="form-label">Search spaces</label>
            <input type="search" id="spacesSearch" class="form-input" placeholder="Name or description" value="${esc(_query)}"></div>`;
        const input = document.getElementById('spacesSearch');
        if (input) input.oninput = () => {
            _query = input.value;
            _renderBody();
            _scheduleLive(_epoch);
        };
    }

    function _renderFreshness() {
        if (_external()) { _publish(); return; }
        const el = document.getElementById('spacesFreshness');
        if (el) el.dataset.stale = String(_queueError);
        if (el) el.innerHTML = _updatedAt
            ? `Consolidation updated ${renderTimestamp(_updatedAt)}. ${_queueError ? 'Update failed — showing last successful data.' : 'Refreshes every 60 s while shown jobs are active.'}${_liveStopped ? ' Automatic refresh stopped; use Refresh to try again.' : ''}`
            : (_queueError ? 'Consolidation data unavailable. Refresh to try again.' : 'Loading consolidation data…');
        const warnings = document.getElementById('spacesQueueWarnings');
        if (warnings) warnings.innerHTML = _queueDenied.map(d => serverMessage(`${d.space_id}: ${d.message || 'Access denied'}`)).join('');
    }

    function _renderBody() {
        if (_external()) { _publish(); return; }
        const wrap = document.getElementById('spacesTableWrap');
        if (!wrap) return;
        if (!_spacesData) { wrap.innerHTML = stateLoading('Loading spaces…'); return; }
        if (_spacesData.status !== 'ok') {
            wrap.innerHTML = stateError({ title: "Couldn't load spaces", message: _spacesData.message, retryAction: 'spaces-refresh' });
            return;
        }
        const rows = _computeRows();
        if (!rows.length) {
            const anySpaces = Array.isArray(_spacesData.spaces) && _spacesData.spaces.length > 0;
            const canCreate = _canCreate(_identity);
            wrap.innerHTML = stateEmpty({
                title: anySpaces ? 'No spaces match your search' : 'No spaces yet',
                hint: anySpaces ? 'Try a different name or description.' : canCreate ? 'Create your first space to get started.' : 'A manager can create the first space.',
                actionHtml: '',
            });
            return;
        }
        wrap.innerHTML = dataTable(['Space', 'Memory', 'Consolidation'], _tableRowsHtml(rows));
    }

    function _applyQueues(resp, requestedIds) {
        if (resp && resp.status === 'ok' && Array.isArray(resp.lanes)) {
            if (!Array.isArray(requestedIds) || _lanesById === null) _lanesById = Object.create(null);
            if (Array.isArray(requestedIds)) requestedIds.forEach(id => { delete _lanesById[id]; });
            resp.lanes.forEach(lane => { if (lane && lane.space_id) _lanesById[lane.space_id] = lane; });
            const retainedDenied = Array.isArray(requestedIds)
                ? _queueDenied.filter(d => !requestedIds.includes(d.space_id)) : [];
            _queueDenied = retainedDenied.concat(Array.isArray(resp.denied_spaces) ? resp.denied_spaces : []);
            _updatedAt = new Date().toISOString();
            _queueError = false;
            _liveStopped = false;
        } else {
            // A failed read cannot turn a known running job into an idle one.
            _queueError = true;
            if (resp && ['rate_limited', 'truncated', 'read_only'].includes(resp.status)) _liveStopped = true;
        }
        _renderFreshness();
    }

    function _setRefreshing(value) {
        _refreshing = value;
        if (_external()) { _publish(); return; }
        const btn = document.getElementById('spacesRefreshBtn');
        if (btn) btn.disabled = value;
    }

    async function _loadTable(epochAtCall) {
        if (_pending || !_current(epochAtCall)) return;
        _clearLive();
        const seq = ++_tableSeq;
        const generation = _sessionGeneration;
        const request = {};
        _pending = request;
        _setRefreshing(true);
        const spacesResp = await callTool('space_list', {}).catch(() => ({ status: 'error', message: 'Request failed' }));
        if (_pending === request) _pending = null;
        if (seq !== _tableSeq || !_current(epochAtCall, generation)) return;
        if (spacesResp?.status === 'ok' || !_spacesData || _spacesData.status !== 'ok') _spacesData = spacesResp;
        if (spacesResp && spacesResp.status === 'ok') cache.spaces = spacesResp.spaces || [];
        _applyQueues(spacesResp?.status === 'ok' ? { status: 'ok', lanes: spacesResp.spaces.map(space => space.consolidation).filter(Boolean) } : spacesResp);
        _renderBody();
        _setRefreshing(false);
        _scheduleLive(epochAtCall);
    }

    // `after` (#1446): a batch just ran, so read even without a known active job.
    async function _refreshActivity(epochAtCall, after = false) {
        if (_pending || !_current(epochAtCall) || document.hidden) return;
        // #1429: while a list is being replaced its old rows stay shown; the
        // new page reads its own queues and restarts the live refresh.
        if (_listLoading) return;
        const ids = _shownSpaces().map(s => s.space_id);
        if (!ids.length || (!after && !_refreshOwed && !ids.some(id => _laneActive(_lanesById && _lanesById[id])))) return;
        const generation = _sessionGeneration;
        const listAtCall = _listSeq;
        const queuesAtCall = _queueGeneration;
        const request = {};
        _pending = request;
        _setRefreshing(true);
        const resp = await callTool('space_list', { include_counts: false }).catch(() => ({ status: 'error' }));
        if (_pending === request) _pending = null;
        if (!_current(epochAtCall, generation)) return;
        // #1429: a list restarted meanwhile (search, filter, sort, Refresh)
        // read its own queues; this older answer must not replace them, and
        // the live refresh carries on for the new list. The legacy entry
        // never restarts a list.
        if (_listSeq !== listAtCall) { _setRefreshing(false); _scheduleLive(epochAtCall); return; }
        // #1446: a batch ended meanwhile; this answer predates its jobs.
        if (_queueGeneration !== queuesAtCall) { _setRefreshing(false); _refreshActivity(epochAtCall, true); return; }
        if (['cursor_invalid', 'access_denied', 'permission_denied'].includes(resp?.code)
            || (resp?.status === 'ok' && Array.isArray(resp.spaces) && ids.some(id => !resp.spaces.some(space => space.space_id === id)))) {
            // Scope expired or shrank while open: old rows are no longer a
            // usable fallback, even if the browser session itself is unchanged.
            _list = null; _allTotal = null; _lanesById = null; _selected = []; _spacesData = null;
            _setRefreshing(false);
            if (_external()) _loadPage(true); else _loadTable(epochAtCall);
            return;
        }
        if (resp && resp.status === 'ok') _refreshOwed = false;
        if (_identity.auth_mode === 'browser') {
            if (_list) _list.accessUnconfirmed = resp?.status !== 'ok';
            if (resp?.status === 'ok') {
                const fresh = new Map(resp.spaces.map(space => [space.space_id, space]));
                _shownSpaces().forEach(space => { space.session_actions = fresh.get(space.space_id)?.session_actions; });
            }
        }
        _applyQueues(resp?.status === 'ok' ? { status: 'ok', lanes: resp.spaces.filter(space => ids.includes(space.space_id)).map(space => space.consolidation).filter(Boolean) } : resp, ids);
        // Preserve the table, search input and the focused anchor. Only its
        // non-interactive children change, so live updates never steal focus.
        // The React entry's keyed rows re-render from the snapshot instead.
        if (!_external()) document.querySelectorAll('#spacesTableWrap .spaces-activity-cell').forEach(cell => {
            const link = cell.querySelector('.spaces-activity-link');
            if (link) link.innerHTML = _activityHtml(_lanesById && _lanesById[cell.dataset.space]);
        });
        _setRefreshing(false);
        _scheduleLive(epochAtCall);
    }

    // #1446: a queue read owed after a batch runs as soon as the tab is shown
    // (headless harnesses may provide no event target).
    document.addEventListener?.('visibilitychange', () => {
        if (!document.hidden && _refreshOwed && _external()) _refreshActivity(_epoch, true);
    });

    registerAction('spaces-refresh', () => {
        if (_external()) { if (_current(_epoch)) _restart(); return; }
        _loadTable(AdminRouter.epoch);
    });

    registerAction('spaces-start-consolidation', data => {
        if (!_current(_epoch) || _batch) return;
        const spaces = _spacesData && _spacesData.status === 'ok' && Array.isArray(_spacesData.spaces) ? _spacesData.spaces : [];
        const spaceId = data.space;
        if (typeof spaceId !== 'string' || !SPACE_ID_RE.test(spaceId) || !_selectableIds().includes(spaceId)) return;
        if (_identity.auth_mode === 'browser') {
            // Reuse the explicit all-agent batch for a human's single row too;
            // the legacy launcher assumes an agent's own-note identity.
            _batch = { phase: 'confirm', ids: [spaceId], scope: 'all', error: '', results: {} };
            _publish();
            return;
        }
        const ctx = { epoch: _epoch, sessionGeneration: _sessionGeneration, identity: _identity };
        openConsolidationLauncher({ spaces, lanes: Object.values(_lanesById || {}), spaceId, ctx,
            onSubmitted: result => {
                if (!_current(ctx.epoch, ctx.sessionGeneration) || !result || !spaces.some(space => space.space_id === result.space_id)) return;
                AdminRouter.go(`/spaces/${encodeURIComponent(result.space_id)}/consolidation`);
            },
        });
    });

    // ═══════════════ Create-space dialog ═══════════════
    // #1876: the React entry draws one DS dialog from the published snapshot;
    // the former modal and its form are retired. This controller keeps every
    // guard of that flow: manage permission, route/session currency, one
    // request in flight, the server's typed partial result (retry_safe and
    // recovery.action) and the ontology draft. Each opening owns a fresh id, so
    // a closed or replaced dialog can never submit into an older target.
    const STALE_CREATE = 'This dialog is out of date. Close it and open Create space again.';
    const SETUP_DRAFT = 'hivemind.portal.space-setup';
    let _create = null;
    let _createSeq = 0;
    function _sameCreateIdentity(identity) {
        const current = _liveIdentity();
        return current === identity || (identity.auth_mode === 'browser' && current.auth_mode === 'browser'
            && !!identity.session_id && identity.session_id === current.session_id
            && identity.user_id === current.user_id && identity.tenant_id === current.tenant_id);
    }
    function _createCurrent(state) {
        return _create === state && _external() && _mount?.isConnected && _current(state.epoch, state.generation)
            && _sameCreateIdentity(state.identity);
    }
    function _createOpen(state) { return _createCurrent(state) && state.phase === 'form'; }
    function _saveCreateSetup(state) {
        const { session_id, user_id, tenant_id } = state.identity;
        if (!session_id || !user_id || !tenant_id || !state.incarnation) return;
        try {
            sessionStorage.setItem(SETUP_DRAFT, JSON.stringify({ session_id, user_id, tenant_id, at: Date.now(),
                spaceId: state.attempt.space_id, incarnation: state.incarnation, short: state.short, shortDone: state.shortDone,
                shortExpected: state.shortExpected, grants: state.grants.map(({ id, kind, name, level, requestId, status }) =>
                    ({ id, kind, name, level, requestId, status })) }));
        } catch { /* The open wizard can still resume when storage is unavailable. */ }
    }
    function _forgetCreateSetup() {
        try { sessionStorage.removeItem(SETUP_DRAFT); } catch { /* Storage can be disabled. */ }
    }
    function _restoreCreateSetup() {
        const identity = _liveIdentity();
        if (identity.auth_mode !== 'browser' || !_hasManage(identity)) return;
        let saved;
        try { saved = JSON.parse(sessionStorage.getItem(SETUP_DRAFT) || 'null'); } catch { return; }
        if (!saved) return;
        if (!identity.session_id || saved.session_id !== identity.session_id || saved.user_id !== identity.user_id
            || saved.tenant_id !== identity.tenant_id || !Number.isFinite(saved.at) || saved.at > Date.now() || Date.now() - saved.at > 30 * 60000
            || !SPACE_ID_RE.test(saved.spaceId || '') || !Array.isArray(saved.grants) || typeof saved.incarnation !== 'string'
            || saved.short !== 'default' && (!Number.isSafeInteger(saved.short) || saved.short < 0)
            || saved.grants.some(grant => !grant || !['user', 'group', 'agent'].includes(grant.kind)
                || !['read', 'write', 'manage'].includes(grant.level)
                || ![grant.id, grant.name, grant.requestId].every(value => typeof value === 'string'))) {
            _forgetCreateSetup();
            return;
        }
        _create = { id: ++_createSeq, epoch: _epoch, generation: _sessionGeneration, identity,
            phase: 'created', idError: '', error: 'Resume the outstanding setup for this space.', recovery: null,
            created: true, incarnation: saved.incarnation, attempt: { space_id: saved.spaceId, rules: '' },
            short: saved.short, shortDone: saved.shortDone === true, shortExpected: saved.shortExpected,
            grants: saved.grants, catalog: [], selected: 'auto' };
    }
    function _ontologyRoot() { return document.getElementById('csOntologySetup'); }
    function _collectPrivateOntology(state) {
        const root = _ontologyRoot();
        const nameInput = root?.querySelector('#csPrivateName');
        if (!state?.custom || !state.data || !nameInput) return;
        state.data.name = nameInput.value;
        root.querySelectorAll('[data-ontology-key]').forEach(input => {
            const row = state.data[input.dataset.ontologyKey]?.[Number(input.dataset.index)];
            if (row) row[input.dataset.field] = input.value;
        });
    }
    // The ontology section repaints from the snapshot; focus stays on the same control.
    function _ontologyChanged(state) {
        if (!_createCurrent(state)) return;
        const root = _ontologyRoot();
        const focusId = root?.contains(document.activeElement) ? document.activeElement.id : '';
        state.revision += 1;
        _publish();
        if (focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
    }
    async function _loadCreationModel(state, name) {
        if (!_createOpen(state)) return;
        // Keep focus inside this step while the preview gives way to the chosen model.
        const setup = _ontologyRoot();
        if (setup?.contains(document.activeElement)) setup.focus({ preventScroll: true });
        const seq = ++state.seq;
        state.preview = null; state.selected = name; state.data = null; state.custom = false; state.catalogOpen = false; state.ontologyError = ''; state.busy = name !== 'auto';
        _ontologyChanged(state);
        if (name === 'auto') { document.getElementById('csOntologyAutomatic')?.focus(); return; }
        let result;
        try { result = await callTool('ontology_get', { space_id: '', name }); }
        catch { result = { status: 'error', message: 'Ontology unavailable.' }; }
        if (!_createOpen(state) || seq !== state.seq) return;
        state.busy = false;
        const preview = result?.status === 'ok' && typeof AdminOntology !== 'undefined' ? AdminOntology.parse(result.content) : null;
        if (preview?.data) state.data = jsyaml.load(result.content, { schema: jsyaml.JSON_SCHEMA });
        else state.ontologyError = 'This model could not be read. Choose another model or Automatic.';
        _ontologyChanged(state);
        const root = _ontologyRoot();
        if (document.activeElement === document.body || root?.contains(document.activeElement)) document.getElementById('csChosenOntology')?.focus();
    }
    registerAction('spaces-ontology-details', async data => {
        const state = _create;
        if (!state || !_createOpen(state) || !state.catalogOpen || state.busy || !state.catalog.some(item => item.name === data.name)) return;
        const seq = ++state.seq;
        const preview = state.preview = { name: data.name, busy: true, data: null, content: '', error: '' };
        _ontologyChanged(state);
        document.getElementById('csOntologyPreview')?.focus();
        let result;
        try { result = await callTool('ontology_get', { space_id: '', name: data.name }); }
        catch { result = null; }
        if (!_createOpen(state) || seq !== state.seq || state.preview !== preview) return;
        preview.busy = false;
        const parsed = result?.status === 'ok' && typeof AdminOntology !== 'undefined' ? AdminOntology.parse(result.content) : null;
        if (parsed?.data) { preview.data = parsed.data; preview.content = result.content; }
        else preview.error = 'This model could not be read. Return to the library and try again.';
        _ontologyChanged(state);
    });
    registerAction('spaces-ontology-preview-back', () => {
        const state = _create;
        if (!state || !_createOpen(state)) return;
        ++state.seq;
        state.preview = null;
        _ontologyChanged(state);
        document.getElementById('csOntologyLibraryTitle')?.focus();
    });
    registerAction('spaces-ontology-browse', () => {
        const state = _create;
        if (!state || !_createOpen(state) || state.busy) return;
        _collectPrivateOntology(state);
        state.catalogOpen = true;
        _ontologyChanged(state);
        document.getElementById('csOntologyLibraryTitle')?.focus();
    });
    registerAction('spaces-ontology-back', () => {
        const state = _create;
        if (!state || !_createOpen(state)) return;
        ++state.seq; state.preview = null;
        state.catalogOpen = false;
        _ontologyChanged(state);
        (document.getElementById('csChosenOntology') || document.getElementById('csOntologyAutomatic'))?.focus();
    });
    registerAction('spaces-ontology-select', data => {
        const state = _create;
        if (!state || !_createOpen(state) || state.busy) return;
        if (data.name === 'auto' || state.catalog.some(item => item.name === data.name)) void _loadCreationModel(state, data.name);
    });
    registerAction('spaces-ontology-customize', () => {
        const state = _create;
        if (!state || !_createOpen(state) || !state.data) return;
        state.custom = true; state.data.name = state.data.name.slice(0, 56) + '-private';
        _ontologyChanged(state);
        document.getElementById('csPrivateName')?.focus();
    });
    for (const action of ['add', 'remove']) registerAction(`spaces-ontology-${action}`, data => {
        const state = _create;
        if (!state || !_createOpen(state) || !state.custom || !['entity_types', 'relation_types'].includes(data.key)) return;
        _collectPrivateOntology(state);
        const rows = state.data[data.key] || (state.data[data.key] = []);
        if (action === 'add') rows.push({ name: '', description: '' });
        else if (Number.isSafeInteger(Number(data.index))) rows.splice(Number(data.index), 1);
        _ontologyChanged(state);
    });

    function _loadCreationCatalog(state) {
        const unavailable = 'Model library unavailable. Automatic setup remains available.';
        callTool('ontology_list', { space_id: '' }).then(result => {
            if (!_createCurrent(state)) return;
            if (result?.status === 'ok' && Array.isArray(result.ontologies)) state.catalog = result.ontologies.filter(item => item && typeof item.name === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(item.name)).map(item => ({ ...item,
                title: item.name.replace(/[-_]+/g, ' ').replace(/^./, letter => letter.toUpperCase()),
                summary: typeof item.description === 'string' ? item.description.split(/\r?\n/)[0] : '',
            }));
            else state.ontologyError = unavailable;
            _collectPrivateOntology(state);
            _ontologyChanged(state);
        }).catch(() => { if (_createCurrent(state)) { state.ontologyError = unavailable; _ontologyChanged(state); } });
    }

    function _openCreate(opener) {
        if (!_external() || !_mount?.isConnected || !_current(_epoch) || _create || _batch) return;
        if (!_canCreate(_liveIdentity())) {
            showToast('error', 'Creating a space requires manage permission.');
            return;
        }
        const state = _create = {
            id: ++_createSeq, epoch: _epoch, generation: _sessionGeneration, identity: _liveIdentity(), opener,
            phase: 'form', idError: '', error: '', recovery: null, attempt: null,
            catalog: [], selected: 'auto', custom: false, data: null, busy: false, ontologyError: '', seq: 0, revision: 0, catalogOpen: false, preview: null,
        };
        _publish();
        _loadCreationCatalog(state);
    }

    // The request that was sent: kept exactly, so a retry repeats it unchanged.
    function _attemptSummary(args) {
        return { spaceId: args.space_id, displayName: args.display_name, description: args.description, rulesLength: args.rules.length,
            ontology: args.ontology_yaml !== undefined ? 'Private definition' : args.ontology || 'Automatic' };
    }

    async function _sendCreate(state, args) {
        state.phase = 'pending'; state.idError = ''; state.error = ''; state.attempt = args;
        _publish();
        let resp;
        try {
            resp = await callTool('space_create', args);
        } catch {
            resp = { status: 'error', message: 'Request failed. The space may have been created: check the Spaces list before trying again.' };
        }
        // Route change: the dialog went with its page; drop the continuation silently.
        if (_create !== state || AdminRouter.epoch !== state.epoch) return;
        if (!_sameCreateIdentity(state.identity) || !_canCreate(_liveIdentity())) {
            state.phase = state.recovery ? 'recovery' : 'form';
            state.error = 'Your session changed while the request was running. Check the Spaces list before trying again.';
            _publish();
            return;
        }
        const back = state.recovery ? 'recovery' : 'form';
        if (resp && resp.status === 'created') {
            if (state.identity.auth_mode === 'browser') {
                state.created = true;
                state.incarnation = resp.space_created_at;
                state.recovery = null;
                await _applyCreateSettings(state);
            } else _completeCreate();
            return;
        }
        if (resp && (resp.status === 'already_exists' || ['space_slug_invalid', 'space_slug_unavailable', 'space_unavailable'].includes(resp.code))) {
            state.phase = back;
            const message = resp.code === 'space_unavailable'
                ? 'Choose another slug. Retired slugs stay reserved.'
                : resp.message || 'This space id already exists.';
            if (back === 'form') state.idError = message; else state.error = message;
            _publish();
            return;
        }
        if (resp && resp.status === 'partial' && resp.recovery_required === true) {
            // Keep the attempted values exactly: a matching retry may be safe, while
            // an incompatible prefix must never be auto-cleaned. Surface the server's
            // typed recovery contract rather than the generic message string.
            const recovery = resp.recovery || {};
            const action = String(recovery.action ?? '');
            state.recovery = {
                message: String(resp.message || 'Space creation is incomplete.'),
                retrySafe: recovery.retry_safe === true,
                retrySafeText: String(recovery.retry_safe),
                action,
                grantRecoveryIsCliOnly: action.includes('recover_access_grants=True'),
            };
            state.phase = 'recovery';
            _publish();
            return;
        }
        state.phase = back;
        state.error = (resp && resp.message) || 'Request failed.';
        _publish();
    }

    function _completeCreate() {
        _forgetCreateSetup();
        _create = null;
        AdminRouter.refresh();
        showToast('ok', 'Space created');
        _publish();
    }

    async function _applyCreateSettings(state) {
        if (!_createCurrent(state) || !_hasManage(_liveIdentity())) return;
        state.phase = 'pending';
        state.error = '';
        _publish();
        const spaceId = state.attempt.space_id;
        _saveCreateSetup(state);
        const fail = message => {
            if (!_createCurrent(state)) return;
            state.phase = 'created';
            state.error = message;
            _publish();
        };
        try {
            const info = await callTool('space_info', { space_id: spaceId });
            if (!_createCurrent(state)) return;
            const policy = info?.automatic_consolidation;
            if (info?.status !== 'ok' || !state.incarnation || policy?.space_created_at !== state.incarnation) {
                fail('The space was created, but its current setup could not be verified. Check the space before continuing.');
                return;
            }
            if (!state.shortDone) {
                if (!state.shortExpected) state.shortExpected = { source: policy.source, threshold: policy.threshold,
                    space_created_at: policy.space_created_at };
                _saveCreateSetup(state);
                const desired = state.short === 'default' ? policy.global_threshold : state.short;
                const source = state.short === 'default' ? 'instance' : 'space';
                // Read the effective setting before replaying an uncertain configuration (#3721: no consent).
                const applied = policy.source === source && policy.threshold === desired;
                if (!applied) {
                    const result = await callTool('space_auto_consolidation', {
                        space_id: spaceId, threshold: state.short, expected: state.shortExpected,
                    });
                    if (!_createCurrent(state)) return;
                    if (result?.status !== 'ok') {
                        fail(result?.message || 'Automatic consolidation could not be configured.');
                        return;
                    }
                }
                state.shortDone = true;
                _saveCreateSetup(state);
            }
            for (const grant of state.grants) {
                if (!_createCurrent(state) || !_hasManage(_liveIdentity())) return;
                if (grant.status === 'committed') continue;
                try {
                    await state.writeGrant(spaceId, state.incarnation, grant);
                    if (!_createCurrent(state)) return;
                    grant.status = 'committed';
                    grant.error = '';
                    _saveCreateSetup(state);
                } catch (error) {
                    if (!_createCurrent(state)) return;
                    grant.status = error.refused ? 'refused' : 'unconfirmed';
                    grant.error = error.message || 'Grant could not be confirmed.';
                    if (error.stepUp || error.sessionLost) break;
                }
            }
            if (state.grants.some(grant => grant.status !== 'committed')) {
                fail('The space is ready. Review the outstanding access grants.');
                return;
            }
            _completeCreate();
        } catch {
            fail('The setup result could not be confirmed. Resume setup to check the remaining operations.');
        }
    }

    async function _submitCreate(state, values, writeGrant) {
        if (!_create || _create !== state || state.phase !== 'form') return;
        state.idError = ''; state.error = '';
        const fail = patch => { Object.assign(state, patch); _publish(); };
        if (!_createCurrent(state)) { fail({ error: STALE_CREATE }); return; }
        if (!_canCreate(_liveIdentity())) { fail({ error: 'Creating a space requires manage permission.' }); return; }
        const spaceId = String(values?.spaceId ?? '').trim();
        const displayName = String(values?.displayName ?? '').trim();
        const description = String(values?.description ?? '').trim();
        const rules = String(values?.rules ?? '');
        if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(spaceId) || spaceId.length > 64) {
            fail({ idError: 'Use up to 64 lowercase letters, digits and single hyphens.' }); return;
        }
        if (description.length > MAX_DESCRIPTION) { fail({ error: `Description too long (max ${MAX_DESCRIPTION} chars).` }); return; }
        if (rules.length > MAX_RULES) { fail({ error: `Rules too long (max ${MAX_RULES} chars).` }); return; }
        if (state.catalogOpen || state.busy || (state.selected !== 'auto' && !state.data)) { fail({ error: 'Choose a model, or go back to Automatic.' }); return; }
        const ontologyArgs = {};
        if (state.custom) {
            _collectPrivateOntology(state);
            ontologyArgs.ontology_yaml = jsyaml.dump(state.data, { noRefs: true });
        } else if (state.selected !== 'auto') ontologyArgs.ontology = state.selected;
        const policy = {};
        if (state.identity.auth_mode === 'browser') {
            if ((values.shortThreshold !== 'default' && (!Number.isSafeInteger(values.shortThreshold) || values.shortThreshold < 0))
                || (values.midThreshold !== 'default' && (!Number.isSafeInteger(values.midThreshold) || values.midThreshold <= 0))
                || !['default', 'on', 'off'].includes(values.archive)
                || !Array.isArray(values.grants) || typeof writeGrant !== 'function') {
                fail({ error: 'Check the memory and access settings before creating the space.' });
                return;
            }
            if (values.midThreshold !== 'default') policy.mid_file_threshold_bytes = values.midThreshold;
            if (values.archive !== 'default') policy.mid_archive_enabled = values.archive === 'on';
            state.short = values.shortThreshold;
            state.shortDone = false;
            state.shortExpected = null;
            state.grants = values.grants.map(grant => ({ ...grant, status: 'pending' }));
            state.writeGrant = writeGrant;
        }
        const label = displayName ? { display_name: displayName } : {};
        await _sendCreate(state, { space_id: spaceId, description, rules, ...label, ...ontologyArgs, ...policy });
    }

    // Retry repeats the stored request unchanged, and only when the server
    // reported it safe. Nothing here deletes, recreates or recovers grants.
    async function _retryCreate(state, writeGrant) {
        if (_createCurrent(state) && state.phase === 'created') {
            state.writeGrant = writeGrant;
            await _applyCreateSettings(state);
            return;
        }
        if (!_createCurrent(state) || state.phase !== 'recovery' || state.recovery?.retrySafe !== true || !state.attempt) return;
        await _sendCreate(state, state.attempt);
    }

    registerAction('spaces-open-create', (data, button) => _openCreate(button));

    function render(contentEl, params, ctx) {
        _clearLive();
        _epoch = ctx.epoch;
        _identity = ctx.identity || {};
        _sessionGeneration = ctx.sessionGeneration ?? currentSessionGeneration();
        _pending = null;
        _spacesData = null;
        _lanesById = null;
        _query = '';
        _updatedAt = null;
        _queueError = false;
        _liveStopped = false;
        _queueDenied = [];
        _refreshing = false;
        _mount = null;
        _clearSearchTimer();
        _list = null;
        _allTotal = null;
        _listQuery = '';
        _listLoading = false;
        _pageRequest = null;
        _pageError = '';
        _listNotice = '';
        _matchNone = false;
        _statuses = [];
        _statusRead = null;
        _statusError = false;
        _sort = 'name';
        _order = 'asc';
        _selected = [];
        _batch = null;
        _create = null;
        _refreshOwed = false;
        if (_external()) {
            contentEl.innerHTML = '<div id="spacesRoot" class="hm-spaces-root"></div>';
            _mount = contentEl.querySelector('#spacesRoot');
            _restoreCreateSetup();
            _publish();
            _loadPage(true);
            return;
        }
        contentEl.innerHTML = `<div class="page spaces-index">
            ${pageHeader('Spaces', `
                <button type="button" class="btn btn-secondary btn-sm" id="spacesRefreshBtn" data-action="spaces-refresh">${icon('refresh')} Refresh</button>
            `)}
            <div class="panel">
                <div id="spacesToolbar"></div>
                <div id="spacesTableWrap" class="spaces-table">${stateLoading('Loading spaces…')}</div>
            </div>
            <p id="spacesFreshness" class="spaces-freshness body-small"></p>
            <div id="spacesQueueWarnings"></div>
        </div>`;
        _renderToolbar();
        _loadTable(_epoch);
    }

    AdminViews.register('spaces', render);
})();
