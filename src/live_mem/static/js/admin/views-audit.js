/**
 * Audit view (P8-6, issue #144; design system #1482).
 *
 * The server payload is retained only in a WeakMap entry keyed by the current
 * route root. Navigating away therefore leaves no module-level strong
 * reference to audit data. Refresh is deliberately manual: one request on
 * initial admin render, then one request for each explicit refresh action.
 *
 * #1482: this controller keeps the request, the identity gate, the epoch and
 * session guards and the payload. When the React shell owns the audit
 * surface, it publishes a display-ready model (the filtered entries are
 * computed here) and React draws it with design-system components; the
 * legacy markup below remains the presentation of a host without that owner.
 */
(function () {
    const viewState = new WeakMap();
    const sentinelStatuses = Object.freeze(['read_only', 'rate_limited', 'truncated']);
    const surface = HivemindLegacyHost.auditView;
    // Latest design-system presentation: a counter, never a reference to a
    // root or its payload, so a stale route's teardown cannot clear a newer one.
    let presentation = 0;

    function _scopeBanner() {
        return `<section class="audit-scope-banner" aria-labelledby="auditScopeTitle">
            <span class="audit-scope-icon" aria-hidden="true">${icon('shield')}</span>
            <div>
                <span class="micro-label" id="auditScopeTitle">In-memory audit scope</span>
                <p>This instance, since restart — console and auth events only, best-effort.</p>
                <p>MCP (<code>/mcp</code>) tool calls are not individually audited here.</p>
                <p>Argument values, including space identifiers, are deliberately not stored; labels may be clipped or redacted.</p>
            </div>
        </section>`;
    }

    function _refreshButton() {
        return `<button type="button" class="btn btn-secondary" data-audit-action="refresh">
            ${icon('refresh')}<span>Refresh</span>
        </button>`;
    }

    function _filters() {
        return `<div class="audit-filters" aria-label="Audit event filters">
            <div class="audit-filter-field">
                <label class="form-label" for="auditEventFilter">Event type</label>
                <select class="form-input" id="auditEventFilter" data-audit-filter="event">
                    <option value="">All event types</option>
                    <option value="admin_tool_call">admin_tool_call</option>
                    <option value="login_success">login_success</option>
                    <option value="login_failed">login_failed</option>
                    <option value="auth_rejected">auth_rejected</option>
                </select>
            </div>
            <div class="audit-filter-field">
                <label class="form-label" for="auditToolFilter">Requested tool</label>
                <input class="form-input mono" id="auditToolFilter" data-audit-filter="tool" placeholder="Literal tool text" autocomplete="off">
            </div>
            <div class="audit-filter-field">
                <label class="form-label" for="auditClientFilter">Client</label>
                <input class="form-input mono" id="auditClientFilter" data-audit-filter="client" placeholder="Literal client text" autocomplete="off">
            </div>
        </div>`;
    }

    function _identityKind(identity) {
        if (!identity || typeof identity !== 'object' || !identity.client_name) {
            return 'missing';
        }
        // A token carries `admin`; a signed-in session carries the operator capability instead (#1618).
        const permissions = Array.isArray(identity.permissions) ? identity.permissions : [];
        return permissions.includes('admin') || identityIsOperator(identity) ? 'admin' : 'non-admin';
    }

    function _resultSlot(root) {
        return root.querySelector('[data-audit-results]');
    }

    function _refreshControl(root) {
        return root.querySelector('[data-audit-action="refresh"]');
    }

    function _setResult(root, html) {
        const slot = _resultSlot(root);
        if (slot) slot.innerHTML = html;
    }

    function _isCurrent(root, state) {
        return root.isConnected && state.epoch === AdminRouter.epoch;
    }

    // The design-system model: entries only once loaded, so neither a pending
    // refresh nor a failure can repaint an older payload.
    function _publish(root, state) {
        if (!_isCurrent(root, state)) return;
        const loaded = state.phase === 'loaded';
        surface.publish({
            mount: root,
            identity: state.identityKind,
            denial: state.denial,
            phase: state.phase,
            notice: state.notice,
            filters: { ...state.filters },
            entries: loaded ? _filteredEntries(state) : [],
            fetched: loaded ? state.entries.length : 0,
            total: state.total,
            capacity: state.capacity,
            scopeNote: state.scopeNote,
            onRefresh: () => _load(root),
            onFilter: (filter, value) => _setFilter(root, filter, value),
        });
    }

    function _setLoading(root, state, loading) {
        if (state.presentation === 'design-system') {
            _publish(root, state);
            return;
        }
        const button = _refreshControl(root);
        if (button) button.disabled = loading;
        if (loading) _setResult(root, stateLoading('Loading audit events…'));
    }

    function _literalIncludes(value, query) {
        if (!query) return true;
        return String(value ?? '').toLowerCase().includes(String(query).toLowerCase());
    }

    function _filteredEntries(state) {
        return state.entries.filter(entry => {
            const eventMatches = !state.filters.event || entry.event === state.filters.event;
            const toolMatches = _literalIncludes(entry.tool, state.filters.tool);
            const clientMatches = _literalIncludes(entry.client, state.filters.client);
            return eventMatches && toolMatches && clientMatches;
        });
    }

    function _eventPill(event) {
        const value = String(event ?? '');
        if (value === 'login_success') return pill('ok', value);
        if (value === 'login_failed' || value === 'auth_rejected') return pill('error', value);
        if (value === 'admin_tool_call') return pill('neutral', value);
        return pill('warn', value || 'unknown');
    }

    function _nullableMono(value, className) {
        if (value === null || value === undefined || value === '') {
            return '<span class="audit-null" aria-label="Not recorded">—</span>';
        }
        return `<span class="${esc(className)} mono">${esc(String(value))}</span>`;
    }

    function _isOverflowMarker(value) {
        if (!value.startsWith('+') || !value.endsWith(' more')) return false;
        const countText = value.slice(1, -5);
        if (!countText || countText.trim() !== countText) return false;
        const count = Number(countText);
        return Number.isInteger(count) && count > 0 && String(count) === countText;
    }

    function _argumentKeyChips(argumentKeys) {
        if (argumentKeys === null || argumentKeys === undefined) {
            return '<span class="audit-null" aria-label="Not recorded">—</span>';
        }
        if (!Array.isArray(argumentKeys) || argumentKeys.length === 0) {
            return '<span class="audit-null">No keys</span>';
        }
        return `<div class="audit-key-list">${argumentKeys.map((key, index) => {
            const value = String(key);
            const isOverflow = index === argumentKeys.length - 1 && _isOverflowMarker(value);
            const className = isOverflow ? 'audit-key-chip audit-key-chip--overflow' : 'audit-key-chip';
            return `<span class="${esc(className)}">${esc(value)}</span>`;
        }).join('')}</div>`;
    }

    function _entryRow(entry) {
        return `<tr>
            <td class="audit-time">${renderTimestamp(entry.ts)}</td>
            <td>${_eventPill(entry.event)}</td>
            <td>${_nullableMono(entry.tool, 'audit-tool')}</td>
            <td>${_argumentKeyChips(entry.arguments_keys)}</td>
            <td>${_nullableMono(entry.client, 'audit-client')}</td>
            <td>${_nullableMono(entry.auth_type, 'audit-auth-type')}</td>
        </tr>`;
    }

    function _renderEntries(root, state) {
        if (state.presentation === 'design-system') {
            _publish(root, state);
            return;
        }
        const returned = esc(String(state.total));
        const capacity = esc(String(state.capacity));
        const fetched = esc(String(state.entries.length));
        const scopeNote = esc(String(state.scopeNote));
        const meta = visible => `<div class="audit-result-meta">
            <span><strong>${esc(String(visible))}</strong> visible of ${fetched} fetched</span>
            <span>Server returned ${returned}; ring capacity ${capacity}</span>
        </div>
        <div class="audit-server-scope">
            <span class="micro-label">Server scope note</span>
            <p>${scopeNote}</p>
        </div>`;

        if (state.entries.length === 0) {
            _setResult(root, `${meta(0)}${stateEmpty({
                title: 'No events recorded since last restart',
                hint: 'A manual refresh reads this instance again.',
            })}`);
            return;
        }

        const entries = _filteredEntries(state);
        if (entries.length === 0) {
            _setResult(root, `${meta(0)}${stateEmpty({
                title: 'No events match these filters',
                hint: 'Change the event, requested tool, or client filter.',
            })}`);
            return;
        }

        const rows = entries.map(_entryRow).join('');
        const table = dataTable(
            ['Time', 'Event', 'Requested tool', 'Argument keys', 'Client', 'Auth type'],
            rows,
        );

        _setResult(root, `${meta(entries.length)}${table}`);
    }

    function _clearPayload(state) {
        state.entries = [];
        state.total = '—';
        state.capacity = '—';
        state.scopeNote = '';
    }

    // One failure path: the payload is dropped first, then the unavailable
    // (sentinel) or error state is shown with the reason the server gave.
    function _finishFailedLoad(root, state, kind, message) {
        _clearPayload(state);
        state.phase = 'error';
        state.notice = { kind, message };
        _setLoading(root, state, false);
        if (state.presentation === 'design-system') return;
        _setResult(root, kind === 'unavailable'
            ? stateUnavailable(message)
            : stateError({ title: "Couldn't load audit events", message }));
    }

    async function _load(root) {
        const state = viewState.get(root);
        if (!state || state.phase === 'loading') return;
        state.phase = 'loading';
        state.notice = null;
        _setLoading(root, state, true);

        try {
            const response = await callTool('admin_audit_recent', { limit: 500 });
            if (!root.isConnected || state.epoch !== AdminRouter.epoch) return;

            if (response && sentinelStatuses.includes(response.status)) {
                _finishFailedLoad(root, state, 'unavailable', String(response.message || 'Audit data is unavailable.'));
                return;
            }
            if (!response || response.status !== 'ok') {
                _finishFailedLoad(root, state, 'error', response && response.message
                    ? String(response.message)
                    : 'The audit tool returned an unexpected response.');
                return;
            }
            if (!Array.isArray(response.entries)) {
                _finishFailedLoad(root, state, 'error', 'The audit response did not include an entries list.');
                return;
            }

            state.entries = response.entries;
            state.total = response.total === null || response.total === undefined
                ? '—'
                : String(response.total);
            state.capacity = response.capacity === null || response.capacity === undefined
                ? '—'
                : String(response.capacity);
            state.scopeNote = response.scope_note === null || response.scope_note === undefined
                ? ''
                : String(response.scope_note);
            state.phase = 'loaded';
            _setLoading(root, state, false);
            _renderEntries(root, state);
        } catch (error) {
            if (!root.isConnected || state.epoch !== AdminRouter.epoch) return;
            _finishFailedLoad(root, state, 'error', error && error.message ? String(error.message) : 'The audit request failed.');
        }
    }

    // Filters stay editable in every state; they only redraw a loaded payload.
    function _setFilter(root, filter, value) {
        const state = viewState.get(root);
        if (!state) return;
        if (filter !== 'event' && filter !== 'tool' && filter !== 'client') return;
        state.filters[filter] = String(value ?? '');
        if (state.presentation === 'design-system') {
            _publish(root, state);
            return;
        }
        if (state.phase !== 'loaded') return;
        _renderEntries(root, state);
    }

    function _wire(root) {
        root.addEventListener('click', event => {
            const button = event.target.closest('[data-audit-action="refresh"]');
            if (!button || !root.contains(button)) return;
            event.preventDefault();
            _load(root);
        });

        root.addEventListener('input', event => {
            const input = event.target.closest('[data-audit-filter]');
            if (!input || !root.contains(input)) return;
            _setFilter(root, input.dataset.auditFilter, input.value);
        });
    }

    function _denial(identityKind, identity) {
        if (identityKind === 'missing') return 'Identity unavailable.';
        if (identityKind === 'non-admin') {
            return identity.auth_mode === 'browser'
                ? 'Requires deployment operator access'
                : 'Requires admin permission';
        }
        return '';
    }

    function _legacyRoot(contentEl, identityKind) {
        const adminControls = identityKind === 'admin'
            ? `${pageHeader('Audit', _refreshButton())}${panel(`${_filters()}<div class="audit-results" data-audit-results aria-live="polite">${stateLoading('Loading audit events…')}</div>`)}`
            : `${pageHeader('Audit')}${panel(`<div class="audit-results" data-audit-results></div>`)}`;

        contentEl.innerHTML = `<div class="page audit-view">
            ${_scopeBanner()}
            ${adminControls}
        </div>`;
        return contentEl.querySelector('.audit-view');
    }

    // #1482: the React owner draws the whole screen into this empty root.
    function _designSystemRoot(contentEl, ctx) {
        contentEl.innerHTML = '<div id="auditPage"></div>';
        const token = ++presentation;
        const signal = ctx && ctx.signal;
        if (signal) signal.addEventListener('abort', () => {
            if (token === presentation) surface.publish({ mount: null });
        }, { once: true });
        return contentEl.firstElementChild;
    }

    function render(contentEl, _params, ctx) {
        const identityKind = _identityKind(ctx && ctx.identity);
        const designSystem = surface.external();
        const root = designSystem ? _designSystemRoot(contentEl, ctx) : _legacyRoot(contentEl, identityKind);
        if (!root) return;
        const state = {
            epoch: ctx ? ctx.epoch : AdminRouter.epoch,
            presentation: designSystem ? 'design-system' : 'legacy',
            identityKind,
            denial: _denial(identityKind, ctx && ctx.identity),
            phase: 'idle',
            notice: null,
            entries: [],
            total: '—',
            capacity: '—',
            scopeNote: '',
            filters: { event: '', tool: '', client: '' },
        };
        viewState.set(root, state);

        // Missing identity and non-admin sessions never send the request.
        if (identityKind !== 'admin') {
            if (designSystem) _publish(root, state);
            else _setResult(root, stateUnavailable(state.denial));
            return;
        }

        if (!designSystem) _wire(root);
        _load(root);
    }

    AdminViews.register('audit', render);
})();
