/** Dashboard (#698, STATS-5): the interactive statistical Dashboard of EPIC #692.
 * One controller, two destinations (#1458). Mode `dashboard` is the analytical page: the
 * summary only. Mode `operations` is the Operator-tools page: one bounded cycle per
 * refresh of `space_activity_summary` and `space_activity_operations` (contract §7, §9.3:
 * two analytics calls), plus, only while the summary reports active consolidations, one
 * operations lookup of their spaces and one `bank_consolidation_queues` read for the live
 * job payloads the shared #779 tiles need. The Operations scope lives in the URL fragment
 * (`#/operator/operations?...`, parsed by the model) so that back/forward and hand-offs
 * from the Dashboard restore it. PortalRefresh owns scheduling; the pure model, charts
 * and panels (dashboard-*.js) own data semantics and markup; this view owns
 * request ownership (generation guards), filters, drill-down and painting.
 * Service health lives in the shell header (§18.3). */
(function () {
    const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
    const ROUTE_RE = /^\/spaces\/[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}(\/consolidation|\/documents\/jobs)?$/;
    const ACTIVE_SPACES_LIMIT = 12;
    const ACTIVE_CARDS_LIMIT = 6;
    const TITLES = {
        dashKpis: 'Key figures', dashTimeline: 'Activity timeline', dashResults: 'Results by family', dashRanking: 'Busiest spaces',
        dashDurations: 'Durations', dashCompaction: 'Compactions', dashLong: 'LONG memory', dashMatrix: 'Space activity',
        dashBacklog: 'Backlog and sizes', dashService: 'Service diagnostics',
    };
    const SECTION_OF = {
        dashKpis: 'kpis', dashTimeline: 'series', dashResults: 'families', dashRanking: 'ranking', dashDurations: 'distributions',
        dashCompaction: 'compaction', dashLong: 'long', dashMatrix: 'heatmap', dashBacklog: 'backlog', dashService: 'service',
    };

    const M = () => globalThis.PortalDashboardModel;
    const P = () => globalThis.PortalDashboardPanels;
    const OPERATIONS = 'operations';
    const ANALYTICS = 'analytics';
    const LOCAL_MESSAGE = 'Not available in local mode.';
    const QUERY_NOTICES = {
        query: 'The link carried too much data: it was ignored.',
    };

    let _viewCtx = null;
    let _spaces = [];
    let _lanes = [];
    let _home = null;

    const external = () => typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.dashboardView?.external();
    function _publish(view) {
        if (!external() || !view?.mount?.isConnected || _home !== view || !_current(view.ctx)) return false;
        // No mutable controller state crosses the presentation boundary.
        const admin = _isAdmin(view.ctx.identity);
        const snapshot = JSON.parse(JSON.stringify({
            feed: view.feed, homeAttention: view.homeAttention, mode: view.mode, notices: view.notices, admin, refused: view.refused,
            filters: view.filters, table: view.table, page: view.page, summary: view.summary,
            ui: view.ui, active: view.active, recent: view.recent, cardLimit: view.cardLimit,
            spaces: _spaces, inventorySuccess: view.inventorySuccess, inventoryError: view.inventoryError || '',
            homeLaneAccessChanged: view.homeLaneAccessChanged,
            busy: PortalRefresh.state().busy, readOnly: _readOnly(view.ctx.identity), canConsolidate: _canConsolidate(view.ctx.identity),
            canIdentity: _canIdentity(view.ctx.identity), detail: view.detail || null,
        }));
        // Instance diagnostics are administrative whatever the page: never hand them to a presentation
        // that was not entitled to them, even if a payload carried the section.
        if (!admin && snapshot.summary && snapshot.summary.data) delete snapshot.summary.data.service;
        const freeze = value => {
            if (value && typeof value === 'object') { Object.values(value).forEach(freeze); Object.freeze(value); }
            return value;
        };
        HivemindLegacyHost.dashboardView.publish(Object.freeze({
            mount: view.mount, snapshot: freeze(snapshot),
            change(name, value) {
                if (_home !== view || !_current(view.ctx) || !view.mount.isConnected) return;
                _onChange({ target: { dataset: { filter: name }, value } });
            },
            homeAction(action, value, extra) { _homeAction(view, action, value, extra); },
            dismiss() {
                if (_home !== view || !_current(view.ctx)) return;
                view.detail = null; _publish(view);
            },
        }));
        return true;
    }

    // Identity and access shortcuts open the native administration. A Google/OIDC browser session
    // (#1593) has the read API tier, so its operator capability decides; token sessions keep manage.
    function _canIdentity(identity) {
        return identity && identity.auth_mode === 'browser'
            ? identity.operator_scope === 'deployment_operator' : _hasManage(identity);
    }
    function _hasManage(identity) {
        if (!identity || !Array.isArray(identity.permissions)) return false;
        return identity.auth_type === 'bootstrap' || identity.permissions.includes('manage') || identity.permissions.includes('admin');
    }

    function _isAdmin(identity) {
        return !!(identity && identity.client_name && Array.isArray(identity.permissions) && identity.permissions.includes('admin'));
    }

    function _canConsolidate(identity) {
        if (identity && identity.caller_kind === 'local_declared') {
            return typeof toolCapabilityHint === 'function'
                && toolCapabilityHint('mid_consolidate', identity).available === true;
        }
        const permissions = identity && Array.isArray(identity.permissions) ? identity.permissions : [];
        return permissions.some(permission => ['write', 'manage', 'admin'].includes(permission));
    }

    // Read-only Portal session (#598, §17.8): no Consolidation route, launcher
    // or instance diagnostics; space links open the consolidated MID memory.
    function _readOnly(identity) {
        return typeof portalSessionIsReadOnly === 'function' && portalSessionIsReadOnly(identity);
    }

    function _spaceActivityHref(identity, spaceId) {
        return '#/spaces/' + encodeURIComponent(spaceId) + (_readOnly(identity) ? '/memory/mid' : '/consolidation');
    }

    function _current(ctx) {
        return !!ctx && AdminRouter.epoch === ctx.epoch && sessionGenerationIsCurrent(ctx.sessionGeneration);
    }

    function _html(el, html) {
        if (el && el.innerHTML !== html) el.innerHTML = html;
    }

    function _line(title) {
        return stateEmpty({ title, compact: true });
    }

    // ═══════════════ Painting: stable focus, roving tab stops, open details ═══════════════

    function _applyRoving(el) {
        const view = _home;
        if (!view || !el || typeof el.querySelectorAll !== 'function') return;
        for (const container of el.querySelectorAll('[data-roving]')) {
            const key = view.ui.roving[container.dataset.rovingId];
            if (!key) continue;
            const items = Array.from(container.querySelectorAll('[data-roving-item]'));
            const target = items.find(item => item.dataset.focusKey === key);
            if (!target) continue;
            items.forEach(item => item.setAttribute('tabindex', item === target ? '0' : '-1'));
        }
    }

    // A repaint that removes the focused control must not drop the keyboard to the document start.
    function _keepFocusInPage(hadFocus) {
        if (!hadFocus) return;
        const active = document.activeElement;
        if (active && active !== document.body) return;
        const content = document.getElementById('content');
        if (content && typeof content.focus === 'function') content.focus({ preventScroll: true });
    }

    function _patch(el, html) {
        if (!el || el.innerHTML === html) return;
        const active = document.activeElement;
        const hadFocus = !!(active && active.dataset && el.contains(active));
        const key = hadFocus ? active.dataset.focusKey : null;
        el.innerHTML = html;
        _applyRoving(el);
        if (key && typeof el.querySelectorAll === 'function') {
            const target = Array.from(el.querySelectorAll('[data-focus-key]')).find(node => node.dataset.focusKey === key);
            if (target && !target.disabled) target.focus({ preventScroll: true });
        }
        _keepFocusInPage(hadFocus);
    }

    function _freshness(el, timestamp, error) {
        _html(el, `${timestamp ? `Updated ${renderTimestamp(timestamp)}` : 'Not updated yet'}${error ? `<p class="state-degraded" role="status">${esc(error)}</p>` : ''}`);
    }

    // ═══════════════ Recent-space tiles (lifetime totals, #633/#699) ═══════════════

    function _consolidationTime(value) {
        if (typeof value !== 'string') return null;
        const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-](\d{2}):(\d{2}))$/.exec(value);
        if (!match) return null;
        const [, year, month, day, hour, minute, second, zoneHour = '0', zoneMinute = '0'] = match;
        if (+month < 1 || +month > 12 || +day < 1 || +day > new Date(Date.UTC(+year, +month, 0)).getUTCDate()
            || +hour > 23 || +minute > 59 || +second > 59 || +zoneHour > 23 || +zoneMinute > 59) return null;
        const timestamp = Date.parse(value);
        return Number.isFinite(timestamp) ? timestamp : null;
    }

    function _cardLayout() {
        const width = document.getElementById('dashRecentSpaces')?.clientWidth || 320;
        const columns = width >= 900 ? 3 : width >= 560 ? 2 : 1;
        const height = window.innerHeight;
        const rows = Math.max(height >= 760 ? 2 : 1, Math.min(4, Math.floor((height - 360) / 240)));
        return { columns, limit: Math.min(12, columns * rows) };
    }

    function _visibleIds(view) {
        return view.recent.slice(0, view.cardLimit).map(space => space.space_id);
    }

    // Tiles are uniform: no tile is highlighted for its position; hover, focus
    // and an explicit selection are the only highlights (CSS).
    function _paintSpaces(view) {
        if (view.mode !== 'dashboard') return;
        if (external()) { view.cardLimit = _cardLayout().limit; _publish(view); return; }
        const parent = document.getElementById('dashRecentSpaces');
        const layout = _cardLayout();
        view.cardLimit = layout.limit;
        parent.style.setProperty('--dash-columns', String(layout.columns));
        const visible = view.recent.slice(0, view.cardLimit);
        const invalidDates = _spaces.filter(space => _consolidationTime(space.last_consolidation) === null
            && ((space.last_consolidation != null && space.last_consolidation !== '')
                || [space.consolidation_count, space.total_notes_processed].some(value => Number.isFinite(value) && value > 0))).length;
        const retained = new Set();
        const counter = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : 'Unavailable';
        visible.forEach((space, index) => {
            retained.add(space.space_id);
            let card = view.cards.get(space.space_id);
            if (!card) {
                card = document.createElement('article'); card.className = 'dash-space-card';
                card.dataset.space = space.space_id; view.cards.set(space.space_id, card);
            }
            const focused = document.activeElement;
            const focusHref = focused && card.contains(focused) ? focused.getAttribute('href') : null;
            _html(card, `<div class="dash-space-card-heading"><span class="micro-label">Last consolidated</span>${renderTimestamp(space.last_consolidation)}</div>
                <h3><a href="${esc('#/spaces/' + encodeURIComponent(space.space_id))}">${esc(space.space_id)}</a></h3>
                <p class="dash-space-description">${esc(space.description || 'Shared project memory')}</p>
                <div class="dash-space-results"><span class="micro-label">Lifetime totals</span><dl>
                    <div><dt>Consolidations</dt><dd>${esc(counter(space.consolidation_count))}</dd></div>
                    <div><dt>Notes processed</dt><dd>${esc(counter(space.total_notes_processed))}</dd></div>
                </dl></div><a class="dash-space-action" href="${esc(_spaceActivityHref(view.ctx.identity, space.space_id))}">${_readOnly(view.ctx.identity) ? 'View memory →' : 'View consolidation →'}</a>`);
            if (parent.children[index] !== card) parent.insertBefore(card, parent.children[index] || null);
            if (focusHref && document.activeElement !== focused) Array.from(card.querySelectorAll('a')).find(link => link.getAttribute('href') === focusHref)?.focus({ preventScroll: true });
        });
        for (const [id, card] of view.cards) if (!retained.has(id)) { card.remove(); view.cards.delete(id); }
        const manage = _hasManage(view.ctx.identity);
        _html(document.getElementById('dashSpacesEmpty'), visible.length ? '' : invalidDates ? _line('Consolidation dates unavailable.')
            : _spaces.length ? _line('No consolidations yet.')
                : stateEmpty({ compact: true, title: 'No spaces yet.', actionHtml: manage ? '<a class="btn btn-secondary btn-sm" href="#/spaces">Create a space</a>' : '' }));
        _html(document.getElementById('dashCardScope'), visible.length
            ? esc(`Latest ${visible.length} of ${view.recent.length} consolidated spaces${invalidDates ? ` · ${invalidDates} consolidation date(s) unavailable` : ''}`) : '');
    }

    function _resizeCards() {
        const view = _home;
        if (!view || view.mode !== 'dashboard' || !_current(view.ctx) || !view.inventorySuccess || document.hidden || !PortalRefresh.state().available) return;
        if (PortalRefresh.state().busy) { view.resizePending = true; return; }
        view.resizePending = false;
        _paintSpaces(view);
    }
    window.addEventListener('resize', _resizeCards);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) _resizeCards(); });

    function _controls() {
        if (!_home || !_current(_home.ctx)) return;
        if (external()) { _publish(_home); if (!PortalRefresh.state().busy && _home.resizePending) _resizeCards(); return; }
        const busy = PortalRefresh.state().busy;
        const button = _home.mode === 'dashboard' ? document.getElementById('dashStartConsolidationBtn') : null;
        if (button) {
            const disabled = !_spaces.length || !_canConsolidate(_home.ctx.identity);
            button.disabled = disabled;
            button.setAttribute('aria-disabled', String(busy || disabled));
        }
        if (!busy && _home.resizePending) _resizeCards();
    }
    document.addEventListener('portal:refresh-change', _controls);

    function _spaceIds() {
        return _spaces.map(space => space.space_id).sort();
    }

    function _applySpaces(resp) {
        _spaces = resp.spaces.filter(space => space && typeof space.space_id === 'string' && SPACE_ID_RE.test(space.space_id))
            .filter((space, index, all) => all.findIndex(other => other.space_id === space.space_id) === index);
        _home.recent = _spaces.filter(space => _consolidationTime(space.last_consolidation) !== null)
            .sort((a, b) => _consolidationTime(b.last_consolidation) - _consolidationTime(a.last_consolidation)
                || (a.space_id < b.space_id ? -1 : a.space_id > b.space_id ? 1 : 0));
        _paintSpaces(_home);
        _paintFilters(_home);
        _controls();
    }

    // ═══════════════ Active consolidations (#779 tiles, job-level details) ═══════════════

    function _activityScope(job) {
        const scope = PortalJobView.scopeLabel(job);
        const agent = typeof job.agent === 'string' ? job.agent : '';
        const requester = typeof job.requested_by === 'string' ? job.requested_by : '';
        const scopeNamesAgent = !!agent && (scope === `Agent: ${agent}` || scope === `Agent ${agent}` || scope === `Local actor: ${agent}`);
        const actors = [];
        if ((job.scope !== 'agent' || job.guarantee !== 'durable') && agent && !scopeNamesAgent && agent !== requester) actors.push(`Agent ${agent}`);
        if (requester && requester !== agent) actors.push(`Requested by ${requester}`);
        else if (requester && !scopeNamesAgent) actors.push(`Requested by ${requester}`);
        return [esc(scope), ...actors.map(actor => `<span class="body-small">${esc(actor)}</span>`)].join('');
    }

    function _jobCard(job) {
        const running = job.status === 'running';
        const label = running ? 'Running' : job.status === 'queued' ? 'Queued' : 'Unknown';
        const position = job.status === 'queued' && Number.isSafeInteger(job.queue_position) && job.queue_position >= 2 ? ` · position ${job.queue_position}` : '';
        const elapsed = running && Number.isFinite(Date.parse(job.started_at))
            ? `<span class="body-small">${Math.max(0, Math.floor((Date.now() - Date.parse(job.started_at)) / 1000))} s elapsed at refresh</span>` : '';
        const tiles = PortalJobView.progressTiles(job);
        return `<article class="dash-job-card${running ? ' dash-job-card--running' : ''}" data-job-id="${esc(String(job.job_id || ''))}" data-space="${esc(job.space_id)}">`
            + `<div class="dash-job-head"><a class="consol-space-name" href="${esc('#/spaces/' + encodeURIComponent(job.space_id))}">${esc(job.space_id)}</a>${statusDot(running ? 'warn' : 'neutral', label + position)}</div>`
            + `<div class="dash-job-kind body-small">${job.kind === 'manual_compaction' ? 'Manual compaction' : 'Consolidation'}</div>`
            + `<div class="dash-job-scope body-small">${_activityScope(job)}</div>${elapsed}${tiles}`
            + `<div class="dash-job-foot">${job.job_id ? `<span title="${esc(job.job_id)}">${copyable(job.job_id, truncateMiddle(job.job_id, 10, 6))}</span><button type="button" class="btn btn-secondary btn-sm" data-action="dash-job" data-job-id="${esc(job.job_id)}" data-space="${esc(job.space_id)}" data-focus-key="job:${esc(job.space_id)}:${esc(job.job_id)}">Details</button>` : ''}</div></article>`;
    }

    function _paintActive(view) {
        if (_publish(view)) return;
        const el = document.getElementById('dashActive');
        if (!el) return;
        const active = view.active;
        if (!active || (!active.jobs.length && !active.error)) { _patch(el, ''); el.hidden = true; return; }
        el.hidden = false;
        const running = active.jobs.filter(job => job.status === 'running').length;
        const queued = active.jobs.filter(job => job.status === 'queued').length;
        const link = _readOnly(view.ctx.identity) ? '' : '<a class="dash-live-link" href="#/consolidation" data-focus-key="open-consolidation">Open Consolidation →</a>';
        const hidden = Math.max(0, active.jobs.length - ACTIVE_CARDS_LIMIT) + (active.more || 0);
        const more = hidden ? `<p class="body-small dash-live-note">${esc(String(hidden))} more active job${hidden === 1 ? '' : 's'} or space${hidden === 1 ? '' : 's'} not shown${_readOnly(view.ctx.identity) ? '.' : ': open Consolidation to follow them.'}</p>` : '';
        const error = active.error ? `<p class="body-small dash-live-note" role="status">${esc(active.error)}</p>` : '';
        const guarantees = PortalJobView.queueGuarantees(active.data?.lanes || []);
        const history = guarantees.entries.length ? `<details class="diagnostic-details body-small dash-live-history"><summary>History details</summary>
            ${guarantees.mixed ? '<p>Mixed queue guarantees across the reported spaces.</p>' : ''}
            ${guarantees.entries.map(({ codes, label, help }) => `<p>Queue guarantee: ${esc(label)}${codes.size ? ` (${[...codes].map(code => `<code>${esc(code)}</code>`).join(', ')})` : ''}. ${esc(help)}</p>`).join('')}
            <p>Queue guarantees describe queued work. Open a job receipt for its own guarantee. The Operations history shows recorded activity within the selected period.</p></details>` : '';
        _patch(el, `<div class="dash-live-head"><span class="dash-pulse" aria-hidden="true"></span><h2 id="dashActiveTitle">${active.jobs.some(job => job.kind === 'manual_compaction') ? 'Active work' : 'Consolidating now'}</h2>`
            + `<span class="dash-live-count" role="status">${running} running · ${queued} queued</span>${link}</div>`
            + `<div class="dash-job-grid">${active.jobs.slice(0, ACTIVE_CARDS_LIMIT).map(_jobCard).join('')}</div>${more}${error}${history}`);
    }

    function _inspectorCurrent(view) {
        if (external()) return _home === view && _current(view.ctx) && view.mount?.isConnected && view.detail?.type === 'job';
        const inspector = view.inspector;
        return inspector && _home === view && _current(view.ctx) && inspector.node.isConnected
            && document.getElementById('dashJobSnapshot') === inspector.node
            && document.getElementById('adminModal')?.style.display === 'flex';
    }

    function _updateInspector(view, error = '') {
        if (!_inspectorCurrent(view)) return;
        const inspector = external() ? view.detail : view.inspector;
        if (!['running', 'queued'].includes(inspector.job.status)) return;
        const lanes = view.active && view.active.data ? view.active.data.lanes : [];
        const match = !error && lanes.flatMap(lane => [lane.running_job, lane.manual_compaction, ...(lane.queued_jobs || []), ...(lane.latest_jobs || [])].filter(Boolean).map(job => ({ ...job, space_id: lane.space_id })))
            .find(job => job.job_id === inspector.job.job_id && job.space_id === inspector.job.space_id);
        if (external()) {
            if (match) { inspector.job = match; inspector.lastSuccess = view.active.lastSuccess; }
            inspector.error = error || (!match ? 'This job is no longer returned for these spaces. The last snapshot is retained; open Consolidation to inspect it.' : '');
            _publish(view); return;
        }
        if (match) {
            inspector.job = match; inspector.lastSuccess = view.active.lastSuccess;
            const focused = document.activeElement;
            const restoreFocus = focused && inspector.node.contains(focused) && focused.dataset;
            _html(inspector.node, PortalJobView.renderJob(match));
            if (restoreFocus) Array.from(inspector.node.querySelectorAll('[data-action]')).find(button =>
                button.dataset.action === restoreFocus.action && button.dataset.value === restoreFocus.value)?.focus();
        }
        _freshness(document.getElementById('dashJobFreshness'), inspector.lastSuccess, error || (!match ? 'This job is no longer returned for these spaces. The last snapshot is retained; open Consolidation to inspect it.' : ''));
    }

    registerAction('dash-job', data => {
        const view = _home;
        if (!view || !_current(view.ctx) || !view.active || !view.active.data) return;
        const jobs = PortalJobView.collectJobs(view.active.data.lanes);
        const job = [...jobs.active, ...jobs.history, ...jobs.unreported].find(item => item.job_id === data.jobId && item.space_id === data.space);
        if (!job) return;
        if (external()) { view.detail = { type: 'job', job, lastSuccess: view.active.lastSuccess, error: '' }; _publish(view); return; }
        const openJobs = _readOnly(view.ctx.identity) ? '' : `<p><a href="${esc('#/spaces/' + encodeURIComponent(job.space_id) + '/consolidation')}" data-action="portal-open-jobs" data-space-id="${esc(job.space_id)}">Open Consolidation</a></p>`;
        showModal('Consolidation job', `<div id="dashJobFreshness"></div><div id="dashJobSnapshot"></div>${openJobs}`);
        view.inspector = { job, lastSuccess: view.active.lastSuccess, node: document.getElementById('dashJobSnapshot') };
        _html(view.inspector.node, PortalJobView.renderJob(job));
        _freshness(document.getElementById('dashJobFreshness'), view.active.lastSuccess, '');
    });

    // Live payloads for the spaces that have active work: bounded, and skipped when there is none.
    // A space whose job inspector is open is read too, so the inspector reaches the terminal result.
    async function _readActive(view, summary, current) {
        const families = M().activeWorkFamilies(view.filters);
        const total = families.reduce((sum, family) => {
            const counts = summary && summary.families && summary.families[family] && summary.families[family].active;
            return sum + (counts && typeof counts === 'object'
                ? ['queued', 'running', 'blocked'].reduce((n, key) => n + (Number.isSafeInteger(counts[key]) ? counts[key] : 0), 0) : 0);
        }, 0);
        const wanted = !view.filters.outcome || view.filters.outcome === 'active';
        const inspector = external() ? view.detail : view.inspector;
        const inspected = _inspectorCurrent(view) && SPACE_ID_RE.test(inspector.job.space_id) ? inspector.job.space_id : '';
        const done = () => { _paintActive(view); _updateInspector(view); };
        if ((!total || !wanted) && !inspected) { view.active = null; done(); return; }
        try {
            let ids = [];
            if (total && wanted) {
                const listing = M().classifyPage(await callTool('space_activity_operations', M().activeWorkArgs(view.filters)));
                if (!current()) return;
                if (!listing.rows) throw new Error('Active operations unavailable');
                ids = [...new Set(listing.rows.filter(row => row.active && row.space).map(row => row.space))];
            }
            if (inspected) ids = [inspected, ...ids.filter(id => id !== inspected)];
            if (!ids.length) { view.active = null; done(); return; }
            const chosen = ids.slice(0, ACTIVE_SPACES_LIMIT);
            const data = await callTool('bank_consolidation_queues', { space_ids: chosen.join(',') });
            if (!current()) return;
            if (!data || data.status !== 'ok' || !Array.isArray(data.lanes)) throw new Error(data?.message || 'Activity read failed');
            const lanes = data.lanes.filter(lane => lane && chosen.includes(lane.space_id));
            const jobs = PortalJobView.collectJobs(lanes);
            _lanes = lanes;
            view.active = {
                data: { ...data, lanes }, jobs: [...jobs.active.filter(job => job.status === 'running'), ...jobs.active.filter(job => job.status === 'queued'), ...jobs.unreported],
                lastSuccess: new Date().toISOString(), error: '', more: Math.max(0, ids.length - chosen.length),
            };
        } catch (error) {
            if (!current()) return;
            // The last live snapshot is kept and labelled; the analytics panels are unaffected.
            const previous = view.active;
            view.active = { data: previous ? previous.data : null, jobs: previous ? previous.jobs : [], lastSuccess: previous ? previous.lastSuccess : null, error: 'Live job detail could not be refreshed.', more: previous ? previous.more : 0 };
            _updateInspector(view, 'Activity read failed. Last snapshot retained.');
        }
        _paintActive(view);
        if (!view.active || !view.active.error) _updateInspector(view);
    }

    // ═══════════════ Summary painting ═══════════════

    function _paintFilters(view) {
        if (_publish(view)) return;
        _patch(document.getElementById('dashFilters'), P().filterBar(view.filters, _spaceIds(), view.mode === OPERATIONS
            ? { label: 'Operations filters', pristine: M().operationsQuery(view.filters, view.table) === '', disabled: view.refused } : {}));
    }

    function _guard(id, render) {
        try { return render(); } catch (_) { return P().section(id.replace(/^dash/, '').toLowerCase(), TITLES[id] || 'Panel', { body: P().failedSection('render_failed') }); }
    }

    function _paintSummary(view) {
        if (_publish(view)) return;
        const s = view.summary;
        const data = s.state === 'ready' ? s.data : null;
        const options = {};
        _patch(document.getElementById('dashScope'), P().scopeLine(view.filters, { updatedAt: s.at, stale: s.stale, summary: data }, options)
            + (view.mode === ANALYTICS ? `<p class="body-small text-muted">${view.filters.outcome ? 'The result filter narrows operation series, rankings and duration samples.' : 'Operation series, rankings, matrix and duration samples include executed states only (succeeded, partial and failed).'} KPIs and measured totals retain all outcomes for the selected families.</p>` : ''));
        _patch(document.getElementById('dashCoverage'), data ? _guard('dashCoverage', () => P().coverageBanner(data, options) + _truncated(data)) : '');
        let notice = '';
        if (s.state === 'loading') notice = P().loading('Loading activity…');
        else if (s.state !== 'ready') {
            notice = `<div class="dash-state dash-state-unavailable" role="status"><span class="micro-label">${s.state === 'disabled' ? 'Disabled' : 'Not available'}</span><p>${esc(s.message || 'Activity analytics are unavailable.')}</p>`
                + (s.state === 'disabled' || s.message === LOCAL_MESSAGE ? '' : '<button type="button" class="btn btn-secondary btn-sm" data-action="dash-retry" data-focus-key="retry-summary">Retry</button>') + '</div>';
        }
        _patch(document.getElementById('dashNotice'), notice);
        const failed = new Map(data ? (Array.isArray(data.errors) ? data.errors : []).filter(item => item && typeof item.section === 'string').map(item => [item.section, item.code]) : []);
        const ui = { hidden: view.ui.hidden, open: view.ui.open, selected: view.ui.selectedBucket, cell: view.ui.cell };
        if (view.mode === ANALYTICS) {
            _patch(document.getElementById('dashKpis'), data ? _guard('dashKpis', () => P().kpiRow(data, true)) : '');
            const charts = data ? M().analyticsCharts(data) : [];
            const groups = [['Activity and reliability', charts.slice(0, 4)], ['Consolidation and inference', charts.slice(4, 6)], ['Memory and backlog', charts.slice(6, 10)]];
            _patch(document.getElementById('analyticsPanels'), data ? groups.map(([title, panels]) => `<section class="dash-analytics-section"><h2>${esc(title)}</h2><div class="dash-grid">${panels.map(chart => P().analyticsPanel(chart, data, view.filters, ui, options)).join('')}</div></section>`).join('') : '');
            return;
        }
        // The service section is administrative: Operations paints it for administrators only.
        const regions = view.mode === OPERATIONS ? (_isAdmin(view.ctx.identity) ? { dashService: () => P().servicePanel(data, ui, options) } : {}) : {
            dashKpis: () => P().kpiRow(data, view.mode === ANALYTICS),
            dashTimeline: () => P().timelinePanel(data, ui, options),
            dashResults: () => P().resultsPanel(data),
            dashRanking: () => P().rankingPanel(data, view.filters),
            dashDurations: () => P().durationsPanel(data),
            dashCompaction: () => P().compactionPanel(data),
            dashLong: () => P().longPanel(data),
            dashMatrix: () => P().matrixPanel(data, ui, options),
            dashBacklog: () => P().backlogPanel(data, view.filters, options),
        };
        for (const [id, render] of Object.entries(regions)) {
            let html = '';
            if (data) {
                const code = failed.get(SECTION_OF[id]);
                html = code ? P().section(id.replace(/^dash/, '').toLowerCase(), TITLES[id], { body: P().failedSection(code) }) : _guard(id, render);
            }
            _patch(document.getElementById(id), html);
        }
    }

    function _truncated(data) {
        const names = Array.isArray(data.truncated_sections) ? data.truncated_sections.filter(name => typeof name === 'string').slice(0, 8) : [];
        return names.length ? `<p class="dash-coverage body-small" role="note">Some lists were shortened to fit the response: ${names.map(esc).join(', ')}.</p>` : '';
    }

    function _paintOperations(view) {
        if (view.mode !== OPERATIONS) return;
        if (_publish(view)) return;
        _patch(document.getElementById('dashOperations'), _guard('dashOperations', () => P().operationsPanel(view.filters, view.table, view.page, _spaceIds(), { disabled: view.refused })));
    }

    // ═══════════════ Reads ═══════════════

    // Home is a consumer of ACT/FEED; it never generates summaries or reads
    // individual spaces on refresh. The legacy Dashboard fallback stays intact.
    const _fullHome = view => view.mode === 'dashboard' && external();
    const HOME_FEED_OPENABLE = new Set(['ok', 'failed', 'pending', 'empty']);
    const HOME_FEED_STATES = new Set([...HOME_FEED_OPENABLE, 'source_unavailable', 'provenance_expired', 'unverifiable']);
    const _homeLive = view => _home === view && _current(view.ctx) && view.mount?.isConnected;
    const _emptyFeed = (state = 'loading', message = '') => ({ state, message, entries: [], pending: null, open: null, source: null });
    function _homeClear(view, message) {
        view.summary = { state: 'unavailable', data: null, message };
        view.feed = _emptyFeed('unavailable', message);
        view.homeAttention = null;
        view.sourceGen++;
        _publish(view);
    }
    async function _readHomeSummary(view, current) {
        // Drop cached confidential values on ANY unsuccessful response. In
        // particular a changed scope must never leave old aggregate values.
        try {
            const answer = await callTool('space_activity_summary', { window: view.filters.window,
                space_ids: view.filters.space || '', compare: false });
            if (!current()) return;
            const parsed = M().classifySummary(answer);
            const denied = answer?.scope?.denied_spaces;
            if (denied?.length || answer?.reason === 'scope_changed' || answer?.code === 'permission_denied') view.homeLaneAccessChanged = true;
            if (answer?.status === 'rate_limited') view.homeRateLimited = true;
            view.summary = parsed.data && !denied?.length
                ? { state: 'ready', data: parsed.data, at: answer.as_of }
                : { state: parsed.kind === 'disabled' ? 'disabled' : 'unavailable', data: null, message: denied?.length ? 'Scope changed. Refresh your spaces.' : parsed.message || answer?.reason || 'Activity is unavailable.' };
        } catch (_) {
            if (!current()) return;
            view.summary = { state: 'error', data: null, message: 'Activity could not be read.' };
        }
        _publish(view);
    }
    async function _readHomeFeed(view, current) {
        // Clear bodies while checking current authority. A source the user was
        // already reading is fetched afresh only after its immutable ref survives.
        const identity = view.ctx.identity;
        // #3099: local mode never has hourly summaries. Its own state keeps Home from presenting it as a delay.
        if (identity?.caller_kind === 'local_declared'
            && typeof toolCapabilityHint === 'function'
            && toolCapabilityHint('space_hourly_summaries', identity).available === false) {
            view.sourceGen++; view.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);
            _publish(view); return;
        }
        const reading = view.feed.source?.state === 'ready' ? { ref: view.feed.open, index: view.feed.source.index } : null;
        view.sourceGen++; view.feed.source = null; _publish(view);
        let answer;
        try { answer = await callTool('space_hourly_summaries', { space_ids: view.filters.space || '', limit: 10, days: 7 }); }
        catch (_) { answer = null; }
        if (!current()) return;
        const valid = answer && ['ok', 'partial'].includes(answer.status) && answer.content === 'untrusted_data'
            && Array.isArray(answer.entries) && answer.entries.length <= 10 && Number.isFinite(Date.parse(answer.as_of));
        if (answer?.status === 'rate_limited') view.homeRateLimited = true;
        if (!valid || answer.scope?.denied?.length) {
            const changed = answer?.scope?.denied?.length || answer?.reason === 'scope_changed' || answer?.code === 'permission_denied';
            if (changed) view.homeLaneAccessChanged = true;
            view.feed = _emptyFeed(answer?.status === 'disabled' ? 'disabled' : 'unavailable',
                _homeFeedMessage(changed ? { reason: 'scope_changed' } : answer));
            _publish(view); return;
        }
        const entries = answer.entries.filter(row => row && SPACE_ID_RE.test(row.space_id || '')
            && (!view.filters.space || row.space_id === view.filters.space)
            && /^[a-f0-9]{32}$/.test(row.ref || '') && HOME_FEED_STATES.has(row.status)
            && Number.isFinite(Date.parse(row.interval?.from)) && Date.parse(row.interval.from) % 3600000 === 0
            && Date.parse(row.interval?.to) === Date.parse(row.interval.from) + 3600000
            && Date.parse(row.interval.to) <= Math.floor(Date.parse(answer.as_of) / 3600000) * 3600000)
            .sort((a, b) => Date.parse(b.interval.from) - Date.parse(a.interval.from) || a.space_id.localeCompare(b.space_id));
        const old = view.feed;
        // Keep row positions while a detail is open, but always use freshly
        // checked data. Source availability can change without a new revision.
        const byRef = new Map(entries.map(row => [row.ref, row]));
        const stillOpen = old.open && HOME_FEED_OPENABLE.has(byRef.get(old.open)?.status);
        const same = JSON.stringify(entries.map(row => row.ref)) === JSON.stringify(old.entries.map(row => row.ref));
        view.feed = { state: entries.length === answer.entries.length ? answer.status : 'partial',
            at: answer.as_of, coverage: answer.coverage, message: '',
            entries: stillOpen && !same ? old.entries.map(row => byRef.get(row.ref)).filter(Boolean) : entries,
            pending: stillOpen && !same ? entries : null, open: stillOpen ? old.open : null, source: null };
        _publish(view);
        if (reading && view.feed.open === reading.ref) await _homeSource(view, reading.ref, reading.index);
    }
    function _homeFeedMessage(answer) {
        const messages = { scope_changed: 'Activity access changed. Refresh to continue.',
            entry_changed: 'This hourly summary changed. Refresh activity.', busy: 'Hourly activity is busy. Refresh later.',
            inventory_unavailable: 'Space access could not be verified. Refresh later.',
            not_started: 'Hourly activity has not started yet.', index_warming: 'Hourly activity is warming up.' };
        return messages[answer?.reason] || (answer?.status === 'disabled' ? 'Hourly summaries are disabled.' :
            answer?.status === 'rate_limited' ? 'Hourly activity is rate limited. Refresh later.' : 'Hourly activity could not be read.');
    }
    async function _readHomeAttention(view, current) {
        let answer;
        try { answer = await callTool('space_activity_operations', { window: view.filters.window,
            space_ids: view.filters.space || '', outcomes: 'failed,blocked', limit: 10 }); } catch (_) { answer = null; }
        if (!current()) return;
        if (answer?.status === 'rate_limited') view.homeRateLimited = true;
        if (answer?.scope?.denied_spaces?.length || answer?.reason === 'scope_changed' || answer?.code === 'permission_denied') view.homeLaneAccessChanged = true;
        const valid = ['ok', 'partial'].includes(answer?.status) && Array.isArray(answer.rows)
            && answer.rows.length <= 10 && !answer.scope?.denied_spaces?.length;
        view.homeAttention = valid ? { rows: answer.rows.filter(row => ['failed', 'blocked'].includes(row.state)
            && SPACE_ID_RE.test(row.space_id || '') && (!view.filters.space || row.space_id === view.filters.space)),
            more: !!answer.next_cursor, at: answer.as_of } : { rows: [], message: answer?.status === 'disabled' ? '' : 'Operation attention could not be verified. Open the space’s Activity for current status.' };
        _publish(view);
    }
    async function _homeSource(view, ref, index) {
        const row = view.feed.entries.find(item => item.ref === ref);
        if (!row || !HOME_FEED_OPENABLE.has(row.status) || view.feed.open !== ref || !Number.isInteger(index) || !row.sources?.some(source => source.index === index)) return;
        const ticket = ++view.sourceGen, gen = view.generation;
        const current = () => _homeLive(view) && view.generation === gen && view.sourceGen === ticket && view.feed.open === ref;
        view.feed.source = { state: 'loading', index }; _publish(view);
        let answer;
        try { answer = await callTool('space_hourly_sources', { space_id: row.space_id, hour: row.interval.from, entry: ref, sources: String(index) }); }
        catch (_) { answer = null; }
        if (!current()) return;
        const source = answer?.sources?.find(item => item.index === index);
        view.feed.source = answer?.status === 'ok' && answer.content === 'untrusted_data' && answer.ref === ref && source
            ? { state: 'ready', index, row: source }
            : { state: 'unavailable', index, message: _homeFeedMessage(answer) };
        // A refusal can mean revoked authorization: discard the listed prose too.
        if (answer?.reason === 'scope_changed' || answer?.code === 'permission_denied') view.homeLaneAccessChanged = true;
        if (['scope_changed', 'entry_changed'].includes(answer?.reason) || answer?.code === 'not_found' || answer?.code === 'permission_denied' || answer?.status === 'error') view.feed = _emptyFeed('unavailable', 'Activity access changed. Refresh to continue.');
        _publish(view);
    }
    function _homeAction(view, action, value, extra) {
        if (!_homeLive(view) || !_fullHome(view)) return;
        if (action === 'open') {
            view.sourceGen++; view.feed.source = null;
            view.feed.open = view.feed.open === value ? null : view.feed.entries.find(row => row.ref === value && HOME_FEED_OPENABLE.has(row.status))?.ref || null;
            if (!view.feed.open && view.feed.pending) { view.feed.entries = view.feed.pending; view.feed.pending = null; }
        } else if (action === 'apply') {
            view.sourceGen++; view.feed.open = null; view.feed.source = null;
            if (view.feed.pending) view.feed.entries = view.feed.pending;
            view.feed.pending = null;
        } else if (action === 'source') { void _homeSource(view, value, extra); return; }
        _publish(view);
    }

    async function _readSummary(view, current) {
        let result;
        try {
            const args = view.mode === ANALYTICS ? M().analyticsSummaryArgs(view.filters) : M().summaryArgs(view.filters);
            result = M().classifySummary(await callTool('space_activity_summary', args));
        } catch (error) {
            if (!current()) return;
            _summaryFailed(view, 'The activity summary could not be read.');
            throw error;
        }
        if (!current()) return;
        if (result.data) {
            view.summary = { state: 'ready', data: result.data, at: new Date().toISOString(), stale: false, message: '' };
            _paintSummary(view);
            if (view.mode === OPERATIONS) await _readActive(view, result.data, current);
            return;
        }
        if (result.kind === 'disabled' || result.kind === 'unavailable') {
            view.active = null; _paintActive(view);
            view.summary = { state: result.kind, data: null, at: null, stale: false, message: result.message };
            _paintSummary(view);
            return;
        }
        // A refused, truncated, rate-limited or unreadable answer is a failed refresh: stale data stay, labelled.
        _summaryFailed(view, result.message || 'The activity summary could not be read.');
        throw new Error('The activity summary could not be read.');
    }

    // Every change of scope resets the summary to loading, so the data kept here are always those of these filters.
    function _summaryFailed(view, message) {
        const s = view.summary;
        if (s.state === 'ready') view.summary = { ...s, stale: true };
        else view.summary = { state: 'error', data: null, at: null, stale: false, message };
        _paintSummary(view);
    }

    async function _loadPage(view, index, { reset = false } = {}) {
        const ticket = ++view.pageGen;
        const current = () => _home === view && _current(view.ctx) && view.pageGen === ticket;
        const page = view.page;
        if (!M().operationsApplicable(view.filters, view.table)) {
            view.page = { state: 'skipped', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: '' };
            _paintOperations(view);
            return;
        }
        if (reset) { page.cursors = [null]; index = 0; }
        const cursor = page.cursors[index] || null;
        const keep = page.state === 'ok' && page.cursors.length && !reset;
        if (!keep) { view.page = { ...page, state: 'loading', rows: [], hasNext: false, index, cursors: page.cursors, stale: false }; _paintOperations(view); }
        let result;
        try {
            result = M().classifyPage(await callTool('space_activity_operations', M().operationsArgs(view.filters, view.table, cursor)));
        } catch (error) {
            if (!current()) return;
            _pageFailed(view, index, 'Operations could not be read.');
            throw error;
        }
        if (!current()) return;
        if (result.rows) {
            const cursors = view.page.cursors.slice(0, index + 1);
            if (result.next) cursors[index + 1] = result.next;
            view.page = { state: 'ok', rows: result.rows, hasNext: !!result.next, index, cursors, stale: false, message: '' };
            _paintOperations(view);
            return;
        }
        if (result.cursorRefused && index > 0) {
            // The snapshot behind that cursor no longer applies: back to the first page, one line, no error wall.
            await _loadPage(view, 0, { reset: true });
            return;
        }
        if (result.kind === 'unavailable' || result.kind === 'disabled') {
            view.page = { state: 'unavailable', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: result.message };
            _paintOperations(view);
            return;
        }
        _pageFailed(view, index, 'Operations could not be read.');
        throw new Error('Operations could not be read.');
    }

    function _pageFailed(view, index, message) {
        const page = view.page;
        if (page.state === 'ok') view.page = { ...page, stale: true };
        else view.page = { state: 'error', rows: [], hasNext: false, index, cursors: page.cursors || [null], stale: false, message };
        _paintOperations(view);
    }

    // ═══════════════ Scope in the URL (#1458) ═══════════════

    // A link may name a space this session cannot see (deleted, revoked, mistyped). Once the authorized
    // inventory is known, such a scope is dropped before any read of this pass, and said so.
    function _scopeToInventory(view) {
        if (view.mode !== OPERATIONS && view.mode !== ANALYTICS && !_fullHome(view)) return;
        const known = new Set(_spaceIds());
        const unknown = [view.filters.space, view.table.space].find(space => space && !known.has(space));
        if (!unknown) return;
        if (_fullHome(view)) { view.generation++; view.dirty = true; _homeClear(view, 'Scope changed. Reloading authorized spaces.'); }
        view.filters = { ...view.filters, space: '' }; view.table = { ...view.table, space: '' };
        view.page = { state: 'loading', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: '' };
        view.notices = [...view.notices.filter(item => !item.startsWith('The space ')), 'The space in this link is not available to this session: all authorized spaces are shown.'];
        _syncUrl(view);
        _paintFilters(view); _paintSummary(view); _paintOperations(view); _paintNotices(view);
    }

    function _paintNotices(view) {
        if (_publish(view)) return;
        _patch(document.getElementById('opsNotices'), view.notices.map(item => `<p class="dash-coverage body-small" role="status">${esc(item)}</p>`).join(''));
    }

    // The scope of an Operations view is recorded as a history entry without dispatching the route:
    // the open page keeps its state, back/forward dispatch it again from the URL.
    function _syncUrl(view) {
        if ((![OPERATIONS, ANALYTICS].includes(view.mode) && !_fullHome(view)) || _home !== view || typeof AdminRouter.record !== 'function') return;
        const path = view.mode === OPERATIONS ? M().operationsPath(view.filters, view.table) : M().analyticsPath(view.filters).replace(/^\/analytics/, view.mode === 'dashboard' ? '/dashboard' : '/analytics');
        AdminRouter.record(path);
    }

    // ═══════════════ Refresh cycle ═══════════════

    async function _pass(view, gen, { inventory, resetPage, isCurrent }) {
        const current = () => _home === view && _current(view.ctx) && view.generation === gen && isCurrent();
        let failure = null;
        if (inventory) {
            try {
                const spacesResp = await callTool('space_list', { include_counts: false });
                if (!current()) return { failure: null };
                if (!spacesResp || spacesResp.status !== 'ok' || !Array.isArray(spacesResp.spaces)) throw new Error(spacesResp?.message || 'Space inventory read failed');
                view.inventorySuccess = new Date().toISOString(); view.inventoryError = ''; view.homeLaneAccessChanged = false; _applySpaces(spacesResp);
                _scopeToInventory(view);
                !external() && _freshness(document.getElementById('dashInventoryFreshness'), view.inventorySuccess, '');
            } catch (error) {
                if (!current()) return { failure: null };
                view.inventoryError = error.message || 'Space inventory read failed';
                if (_fullHome(view)) { _homeClear(view, 'Space access could not be refreshed.'); return { failure: error }; }
                _publish(view);
                failure = error; !external() && _freshness(document.getElementById('dashInventoryFreshness'), view.inventorySuccess, error.message || 'Space inventory read failed');
                if (!external() && !view.inventorySuccess) _html(document.getElementById('dashSpacesEmpty'), stateUnavailable('Recent consolidations unavailable. Retry the overview.'));
            }
        }
        if (!current()) return { failure: null };
        const jobs = _fullHome(view) && !view.refused ? [_readHomeSummary(view, current), _readHomeFeed(view, current), _readHomeAttention(view, current)] : view.mode === 'dashboard' ? [] : [_readSummary(view, current)];
        if (view.mode === OPERATIONS && (resetPage || view.page.index === 0)) jobs.push(_loadPage(view, 0, { reset: resetPage }));
        const settled = await Promise.allSettled(jobs);
        for (const item of settled) if (item.status === 'rejected') failure ||= item.reason;
        return { failure };
    }

    async function _refreshHome({ automatic, isCurrent, request }) {
        const view = _home;
        if (!view || !_current(view.ctx) || !isCurrent()) return;
        if (_fullHome(view)) {
            if (automatic && view.homeRateLimited) return { follow: false };
            if (!automatic) view.homeRateLimited = false;
        }
        // Entry and an explicit Refresh re-read the space inventory; filter changes never do. Only the
        // React Home timer re-reads it too (one call per cycle), so its consolidation lanes and a
        // silently revoked space stay current (#2136); other timers never read the inventory.
        let inventory = !(request && request.scope === 'filters') && (!automatic || _fullHome(view));
        let failure = null;
        do {
            view.dirty = false;
            const result = await _pass(view, view.generation, { inventory, resetPage: !automatic, isCurrent });
            inventory = false;
            failure ||= result.failure;
        } while (view.dirty && _home === view && _current(view.ctx) && isCurrent());
        if (!_home || _home !== view || !_current(view.ctx) || !isCurrent()) return;
        if (failure) throw failure;
        return { follow: !view.homeRateLimited };
    }

    function _requestCycle(view) {
        view.dirty = true;
        void PortalRefresh.refresh({ scope: 'filters' }).catch(() => {});
    }

    // ═══════════════ Filters and drill-down ═══════════════

    function _resetSelection(view) {
        view.ui.selectedBucket = null; view.ui.cell = null;
    }

    // One entry point for every change of scope: filters first (a full cycle reloads the table
    // too), else only the table. A filter change clears the table override it makes redundant.
    function _setFilters(view, patch, tablePatch = {}) {
        if (view.refused) return false;
        const before = JSON.stringify(view.filters);
        const next = M().normalizeFilters({ ...view.filters, ...patch });
        const cleared = {};
        if (next.window !== view.filters.window) cleared.range = null;
        if (next.space !== view.filters.space) cleared.space = '';
        if (next.family !== view.filters.family) cleared.family = '';
        const table = M().normalizeTable({ ...view.table, ...cleared, ...tablePatch });
        const tableChanged = JSON.stringify(table) !== JSON.stringify(view.table);
        if (JSON.stringify(next) === before) {
            if (tableChanged) _setTable(view, tablePatch);
            return false;
        }
        if (_fullHome(view)) { view.feed = _emptyFeed(); view.homeAttention = null; view.sourceGen++; }
        view.filters = next;
        view.table = table;
        view.generation += 1;
        // Rows of the old scope never outlive it: a page read still in flight is dropped and the table restarts at page one,
        // whichever cycle (timer or explicit) the change joins.
        view.pageGen += 1;
        view.page = { state: 'loading', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: '' };
        _paintOperations(view);
        _resetSelection(view);
        view.summary = { state: 'loading', data: null, at: null, stale: false, message: '' };
        view.active = null; _paintActive(view);
        _paintFilters(view); _paintSummary(view);
        _syncUrl(view);
        _requestCycle(view);
        return true;
    }

    function _setTable(view, patch, { reload = true } = {}) {
        if (view.refused) return;
        view.table = M().normalizeTable({ ...view.table, ...patch });
        _syncUrl(view);
        if (reload) void _loadPage(view, 0, { reset: true }).catch(() => {});
        else _paintOperations(view);
    }

    // #2118: drill-downs open the Activity tab of their space; without a known space they go nowhere
    // (the view offers none). There is no deployment-wide operations page to fall back to.
    function _handoff(view, patch) {
        if (view.mode !== 'dashboard' && view.mode !== ANALYTICS) return;
        const path = M().activityHandoff(view.filters, patch);
        if (path) AdminRouter.go(path);
    }

    const withHome = fn => (data, node) => {
        const view = _home;
        if (!view || !_current(view.ctx)) return;
        fn(view, data || {}, node);
    };

    registerAction('dash-window', withHome((view, data) => { _setFilters(view, { window: data.window }); }));
    registerAction('dash-reset', withHome(view => {
        const changed = _setFilters(view, M().defaultFilters(), M().defaultTable());
        _resetSelection(view);
        if (!changed) _paintSummary(view);
        _paintFilters(view);
    }));
    registerAction('dash-space', withHome((view, data) => {
        _setFilters(view, { space: String(data.key ?? '') });
    }));
    registerAction('dash-outcome', withHome((view, data) => {
        if (view.mode === ANALYTICS) _handoff({ ...view, filters: { ...view.filters, outcome: data.outcome } }, { family: data.family });
        else _setFilters(view, { family: data.family, outcome: data.outcome });
    }));
    registerAction('dash-analytics-drill', withHome((view, data) => {
        if (view.mode !== ANALYTICS) return;
        const family = M().OP_FAMILIES.includes(data.family) ? data.family : '';
        const outcome = [...M().TERMINAL, 'active', 'all_terminal', 'executed'].includes(data.outcome) ? data.outcome : '';
        const space = SPACE_ID_RE.test(data.space || '') ? data.space : '';
        const filters = outcome ? { ...view.filters, outcome } : view.filters;
        _handoff({ ...view, filters }, { family, space });
    }));
    registerAction('dash-analytics-day', withHome((view, data) => {
        if (view.mode !== ANALYTICS) return;
        const range = M().normalizeTable({ range: { from: data.from, to: data.to } }).range;
        const family = M().OP_FAMILIES.includes(data.family) ? data.family : '';
        const outcome = [...M().TERMINAL, 'active', 'all_terminal', 'executed'].includes(data.outcome) ? data.outcome : view.filters.outcome;
        const space = SPACE_ID_RE.test(data.space || '') ? data.space : '';
        if (range) _handoff({ ...view, filters: { ...view.filters, outcome } }, { range, family, space });
    }));
    registerAction('dash-series', withHome((view, data) => {
        const hidden = new Set(view.ui.hidden);
        if (hidden.has(data.family)) hidden.delete(data.family); else hidden.add(data.family);
        view.ui.hidden = [...hidden];
        if (view.summary.state === 'ready') _paintSummary(view);
    }));
    registerAction('dash-bucket', withHome((view, data) => {
        const summary = view.summary.state === 'ready' ? view.summary.data : null;
        const index = Number(data.index);
        if (!summary || !Number.isInteger(index)) return;
        const range = M().bucketRange(summary, index);
        if (range) _handoff({ ...view, filters: { ...view.filters, outcome: view.filters.outcome || 'executed' } }, { range });
    }));
    registerAction('dash-cell', withHome((view, data) => {
        const summary = view.summary.state === 'ready' ? view.summary.data : null;
        const index = Number(data.index);
        if (!summary || !Number.isInteger(index) || !SPACE_ID_RE.test(data.space || '')) return;
        const range = M().bucketRange(summary, index);
        if (range) _handoff({ ...view, filters: { ...view.filters, outcome: view.filters.outcome || 'executed' } }, { range, space: data.space });
    }));
    registerAction('dash-bin', withHome((view, data) => {
        const summary = view.summary.state === 'ready' ? view.summary.data : null;
        if (!summary || !M().OP_FAMILIES.includes(data.family)) return;
        const distribution = M().distributionView(summary, data.family);
        const bin = M().durationBinRange(distribution.edges, Number(data.bin));
        if (bin) _handoff({ ...view, filters: { ...view.filters, outcome: view.filters.outcome || 'executed' } }, { family: data.family, minDuration: bin.min, maxDuration: bin.max });
    }));
    registerAction('dash-inspect', withHome((view, data) => {
        if (M().OP_FAMILIES.includes(data.family)) _handoff(view, { family: data.family });
    }));
    registerAction('dash-clear-table', withHome((view, data) => {
        if (view.mode !== OPERATIONS) return;
        const patch = data.field === 'range' ? { range: null } : data.field === 'duration' ? { minDuration: null, maxDuration: null }
            : data.field === 'family' ? { family: '' } : data.field === 'space' ? { space: '' } : null;
        if (!patch) return;
        if (data.field === 'range') { view.ui.selectedBucket = null; view.ui.cell = null; _paintSummary(view); }
        if (data.field === 'space') { view.ui.cell = null; _paintSummary(view); }
        _setTable(view, patch);
    }));
    registerAction('dash-newer', withHome(view => { if (view.page.state === 'ok' && view.page.index > 0) void _loadPage(view, view.page.index - 1).catch(() => {}); }));
    registerAction('dash-older', withHome(view => { if (view.page.state === 'ok' && view.page.hasNext) void _loadPage(view, view.page.index + 1).catch(() => {}); }));
    registerAction('dash-retry', withHome(view => {
        if (view.refused) return;
        if (view.summary.state !== 'ready') { view.summary = { ...view.summary, state: 'loading', message: '' }; _paintSummary(view); }
        view.generation += 1; _requestCycle(view);
    }));
    registerAction('dash-op', withHome((view, data) => {
        const row = view.page.rows[Number(data.index)];
        if (!row) return;
        if (external()) { view.detail = { type: 'operation', row }; _publish(view); return; }
        showModal(`${row.familyLabel}${row.space ? ' in ' + row.space : ''}`, P().operationDetail(row, { readOnly: _readOnly(view.ctx.identity) }));
    }));
    registerAction('dash-go', withHome((view, data) => {
        if (typeof data.route !== 'string' || !ROUTE_RE.test(data.route)) return;
        if (external()) { view.detail = null; _publish(view); } else closeModal();
        AdminRouter.go(data.route);
    }));
    registerAction('dash-start-consolidation', () => {
        if (external() || !_current(_viewCtx) || !_canConsolidate(_viewCtx.identity) || !_spaces.length) return;
        const ctx = _viewCtx, spaces = _spaces;
        openConsolidationLauncher({ spaces, lanes: _lanes, ctx, onSubmitted: result => {
            if (!_current(ctx) || !result || !spaces.some(space => space.space_id === result.space_id)) return;
            AdminRouter.go(`/spaces/${encodeURIComponent(result.space_id)}/consolidation`);
        } });
    });

    // ═══════════════ Native events: selects, roving focus, readout, open details ═══════════════

    function _onChange(event) {
        const view = _home;
        const select = event.target && event.target.dataset ? event.target : null;
        if (!view || !_current(view.ctx) || !select || !select.dataset.filter) return;
        const name = select.dataset.filter;
        const value = String(select.value ?? '');
        if (name === 'window') _setFilters(view, { window: value });
        else if (name === 'space') _setFilters(view, { space: value });
        else if (name === 'family') _setFilters(view, { family: value });
        else if (name === 'outcome') _setFilters(view, { outcome: value });
        else if (name === 'rankBy') _setFilters(view, { rankBy: value });
        else if (name === 'origin') _setTable(view, { origin: value });
        else if (name === 'limit') _setTable(view, { limit: Number(value) });
    }

    function _focusItem(view, container, item) {
        for (const other of container.querySelectorAll('[data-roving-item]')) other.setAttribute('tabindex', other === item ? '0' : '-1');
        if (container.dataset.rovingId && item.dataset.focusKey) view.ui.roving[container.dataset.rovingId] = item.dataset.focusKey;
        item.focus();
    }

    function _onKeydown(event) {
        const view = _home;
        const target = event.target && typeof event.target.closest === 'function' ? event.target.closest('[data-roving-item]') : null;
        if (!view || !target) return;
        const container = target.closest('[data-roving]');
        if (!container) return;
        const items = Array.from(container.querySelectorAll('[data-roving-item]'));
        const index = items.indexOf(target);
        let next = null;
        if (container.dataset.roving === 'grid') {
            const row = Number(target.dataset.row), col = Number(target.dataset.col);
            const at = (r, c) => items.find(item => Number(item.dataset.row) === r && Number(item.dataset.col) === c);
            const last = Math.max(...items.map(item => Number(item.dataset.col)));
            const bottom = Math.max(...items.map(item => Number(item.dataset.row)));
            if (event.key === 'ArrowRight') next = at(row, col + 1);
            else if (event.key === 'ArrowLeft') next = at(row, col - 1);
            else if (event.key === 'ArrowDown') next = at(row + 1, col);
            else if (event.key === 'ArrowUp') next = at(row - 1, col);
            else if (event.key === 'Home') next = event.ctrlKey ? at(0, 0) : at(row, 0);
            else if (event.key === 'End') next = event.ctrlKey ? at(bottom, last) : at(row, last);
        } else if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = items[Math.min(items.length - 1, index + 1)];
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = items[Math.max(0, index - 1)];
        else if (event.key === 'Home') next = items[0];
        else if (event.key === 'End') next = items[items.length - 1];
        if (!next) return;
        event.preventDefault();
        _focusItem(view, container, next);
    }

    function _readoutOf(node) {
        const chart = node && typeof node.closest === 'function' ? node.closest('.dash-chart') : null;
        return chart ? chart.querySelector('[data-readout-target]') : null;
    }

    function _onReadout(event) {
        const bucket = event.target && typeof event.target.closest === 'function' ? event.target.closest('[data-action="dash-bucket"]') : null;
        const readout = _readoutOf(bucket);
        if (bucket && readout) readout.textContent = bucket.dataset.readout || '';
    }

    function _onReadoutEnd(event) {
        const bucket = event.target && typeof event.target.closest === 'function' ? event.target.closest('[data-action="dash-bucket"]') : null;
        const readout = _readoutOf(bucket);
        if (bucket && readout) readout.textContent = readout.dataset.rest || '';
    }

    function _onToggle(event) {
        const view = _home;
        const details = event.target && event.target.dataset ? event.target : null;
        if (!view || !details || !details.dataset.details) return;
        const open = new Set(view.ui.open);
        if (details.open) open.add(details.dataset.details); else open.delete(details.dataset.details);
        view.ui.open = [...open];
    }

    // ═══════════════ Render ═══════════════

    function _queryNotices(rejected) {
        if (!rejected.length) return [];
        if (rejected.includes('query')) return [QUERY_NOTICES.query];
        return [`These link parameters were not valid and were ignored: ${rejected.join(', ')}.`];
    }

    // Local mode reads the analytics (profile L, #1666). Should the capability hint ever mark them
    // unavailable for a declared-local caller, say so up front and ask nothing.
    function _localRefusal(identity) {
        return identity.caller_kind === 'local_declared'
            && typeof toolCapabilityHint === 'function' && toolCapabilityHint('space_activity_operations', identity).available === false;
    }

    function render(contentEl, params, ctx, mode = 'dashboard') {
        const identity = ctx.identity || {};
        const operations = mode === OPERATIONS;
        const parsed = operations ? M().parseOperationsQuery(params && params.query)
            : mode === ANALYTICS || (mode === 'dashboard' && external()) ? M().parseAnalyticsQuery(params && params.query) : null;
        _viewCtx = { epoch: ctx.epoch, sessionGeneration: ctx.sessionGeneration ?? currentSessionGeneration(), identity };
        _spaces = []; _lanes = [];
        _home = {
            mode, notices: parsed ? _queryNotices(parsed.rejected) : [], refused: false,
            ctx: _viewCtx, recent: [], cards: new Map(), cardLimit: _cardLayout().limit, resizePending: false, dirty: false,
            feed: _emptyFeed(), sourceGen: 0,
            generation: 0, pageGen: 0, inventorySuccess: null, active: null, inspector: null,
            filters: parsed ? parsed.filters : M().defaultFilters(), table: parsed ? parsed.table : M().defaultTable(),
            ui: { hidden: [], selectedBucket: null, cell: null, open: [], roving: {} },
            summary: { state: 'loading', data: null, at: null, stale: false, message: '' },
            page: { state: 'loading', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: '' },
        };
        const start = mode === 'dashboard' && _canConsolidate(identity) ? '<button type="button" class="btn btn-primary btn-sm" id="dashStartConsolidationBtn" data-action="dash-start-consolidation" disabled>Start a consolidation</button>' : '';
        const page = operations ? `<div class="page dash-page" id="dashPage">
            ${pageHeader('Operations')}
            <div id="dashFilters"></div>
            <div id="dashScope"></div>
            <div id="opsNotices"></div>
            <div id="dashCoverage"></div>
            <div id="dashNotice"></div>
            <section id="dashActive" class="dash-live" aria-labelledby="dashActiveTitle" hidden></section>
            <div id="dashOperations"></div>
            <div id="dashService"></div>
        </div>` : `<div class="page dash-page" id="dashPage">
            ${pageHeader(mode === ANALYTICS ? 'Analytics' : 'Home', start)}
            ${mode === ANALYTICS ? `<div id="dashFilters"></div><div id="dashScope"></div><div id="opsNotices"></div>
            <div id="dashCoverage"></div><div id="dashNotice"></div><div id="dashKpis"></div><div id="analyticsPanels"></div>` : ''}
            ${mode === ANALYTICS ? '' : `<section class="dash-consolidated" aria-labelledby="dashRecentTitle">
                <div class="dash-section-heading"><div><h2 id="dashRecentTitle">Recently consolidated</h2><p id="dashCardScope" class="body-small text-muted"></p></div></div>
                <div id="dashInventoryFreshness" class="body-small text-muted"></div><div id="dashRecentSpaces" class="dash-space-grid"></div><div id="dashSpacesEmpty">${stateLoading('Loading recent consolidations…')}</div>
            </section>`}
        </div>`;
        contentEl.innerHTML = external() ? '<div id="dashboardRoot"></div>' : page;
        if (external()) { _home.mount = document.getElementById('dashboardRoot'); _publish(_home); }
        const root = typeof contentEl.querySelector === 'function' ? contentEl.querySelector('#dashPage') : null;
        if (root && typeof root.addEventListener === 'function') {
            root.addEventListener('change', _onChange);
            root.addEventListener('keydown', _onKeydown);
            root.addEventListener('mouseover', _onReadout);
            root.addEventListener('focusin', _onReadout);
            root.addEventListener('mouseout', _onReadoutEnd);
            root.addEventListener('focusout', _onReadoutEnd);
            root.addEventListener('toggle', _onToggle, true);
        }
        const grid = document.getElementById('dashRecentSpaces');
        if (grid) grid.style.setProperty('--dash-columns', String(_cardLayout().columns));
        if ((operations || mode === ANALYTICS || _fullHome(_home)) && _localRefusal(identity)) {
            // The refusal outlives every later interaction: no handler below reads or reloads for a refused view.
            if (_fullHome(_home)) _home.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);
            _home.refused = true;
            _home.summary = { state: 'unavailable', data: null, at: null, stale: false, message: LOCAL_MESSAGE };
            _home.page = { state: 'unavailable', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: LOCAL_MESSAGE };
            _paintFilters(_home); _paintSummary(_home); _paintOperations(_home); _paintNotices(_home);
            if (!_fullHome(_home)) return;
        }
        if ((mode === ANALYTICS || _fullHome(_home)) && !identity.client_name && identity.caller_kind !== 'local_declared') {
            if (_fullHome(_home)) _home.feed = _emptyFeed('unavailable', _localRefusal(identity) ? LOCAL_MESSAGE : 'Identity unavailable.');
            _home.refused = true;
            _home.summary = { state: 'unavailable', data: null, at: null, stale: false, message: 'Identity unavailable.' };
            _paintFilters(_home); _paintSummary(_home);
            return;
        }
        _paintFilters(_home); _paintSummary(_home); _paintOperations(_home); _paintActive(_home); _paintNotices(_home);
        PortalRefresh.register({ refresh: _refreshHome, canAuto: () => _current(_viewCtx) }, _viewCtx);
        if (!PortalRefresh.state().available) {
            const message = 'Refresh unavailable. Sign out and sign in again.';
            if (external()) { _home.summary = { state: 'error', data: null, message }; _home.inventoryError = message; _publish(_home); return; }
            _html(document.getElementById('dashNotice'), stateUnavailable(message));
            _html(document.getElementById('dashOperations'), '');
            _html(document.getElementById('dashSpacesEmpty'), stateUnavailable(message));
            return;
        }
        void PortalRefresh.refresh().catch(() => {});
    }

    AdminViews.register('operations', (contentEl, params, ctx) => render(contentEl, params, ctx, OPERATIONS));
    AdminViews.register('analytics', (contentEl, params, ctx) => render(contentEl, params, ctx, ANALYTICS));
    AdminViews.register('dashboard', (contentEl, params, ctx) => render(contentEl, params, ctx, 'dashboard'));
})();
