"""Home read budget is exercised with its real shared refresh controller."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / 'src/live_mem/static/js/admin/views-dashboard.js'
RUNTIME = ROOT / 'tests/js/admin_home_runtime.mjs'


def test_home_runtime():
    result = subprocess.run([shutil.which('node'), str(RUNTIME), str(VIEW)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'admin Home runtime: ok' in result.stdout


@pytest.mark.parametrize("old,new", [
    # Retained from #633/#699: tile inventory, ranking and layout.
    ("Math.min(12, columns * rows)", "columns * rows + 20"),
    ("const spacesResp = await callTool('space_list', { include_counts: false });", "const spacesResp = await callTool('space_list', { include_counts: true });"),
    ("Number.isFinite(value) && value > 0", "false"),
    ("_consolidationTime(b.last_consolidation) - _consolidationTime(a.last_consolidation)", "_consolidationTime(a.last_consolidation) - _consolidationTime(b.last_consolidation)"),
    ("height >= 760 ? 2 : 1", "1"),
    ('<span class="micro-label">Last consolidated</span>', '<span class="micro-label">${index === 0 ? \'Latest consolidation\' : \'Last consolidated\'}</span>'),
    # Retained: shared refresh ownership, follow-up and unavailable controller.
    ('return { follow: !view.homeRateLimited };', 'return { follow: !!view.active };'),
    ("if (!PortalRefresh.state().available) {", "if (false) {"),
    ("if (!external() && !view.inventorySuccess) _html(document.getElementById('dashSpacesEmpty'), stateUnavailable('Recent consolidations unavailable. Retry the overview.'));", ""),
    # #698 ownership: a late answer of an old scope never paints, the newest scope is always read.
    ("const current = () => _home === view && _current(view.ctx) && view.generation === gen && isCurrent();", "const current = () => true;"),
    ("const current = () => _home === view && _current(view.ctx) && view.pageGen === ticket;", "const current = () => true;"),
    ("} while (view.dirty && _home === view && _current(view.ctx) && isCurrent());", "} while (false);"),
    # #698 call budget: the inventory only on entry or an explicit refresh; the live lookup only while work is active, bounded.
    # #2136: only the React Home timer also re-reads it, for its consolidation lanes.
    ("let inventory = !(request && request.scope === 'filters') && (!automatic || _fullHome(view));", "let inventory = true;"),
    ("let inventory = !(request && request.scope === 'filters') && (!automatic || _fullHome(view));", "let inventory = !(request && request.scope === 'filters');"),
    ("if (total && wanted) {\n                const listing", "if (wanted) {\n                const listing"),
    ("const chosen = ids.slice(0, ACTIVE_SPACES_LIMIT);", "const chosen = ids;"),
    ("active.jobs.slice(0, ACTIVE_CARDS_LIMIT).map(_jobCard)", "active.jobs.map(_jobCard)"),
    ("data.lanes.filter(lane => lane && chosen.includes(lane.space_id))", "data.lanes"),
    ("{ space_ids: chosen.join(',') }", "{ space_ids: '' }"),
    ("const wanted = !view.filters.outcome || view.filters.outcome === 'active';", "const wanted = true;"),
    # #698 stale handling and scope isolation.
    ("if (s.state === 'ready') view.summary = { ...s, stale: true };", "if (false) view.summary = { ...s, stale: true };"),
    ("view.summary = { state: 'loading', data: null, at: null, stale: false, message: '' };\n        view.active = null; _paintActive(view);", "view.summary = view.summary;\n        view.active = null; _paintActive(view);"),
    ("jobs.push(_loadPage(view, 0, { reset: resetPage }));", "jobs.push(_loadPage(view, 0, { reset: false }));"),
    ("if (result.cursorRefused && index > 0) {", "if (false) {"),
    ("if (view.mode === OPERATIONS && (resetPage || view.page.index === 0)) jobs.push(", "if (view.mode === OPERATIONS) jobs.push("),
    # A change of scope drops the table of the old scope, whichever cycle it joins.
    ("        view.pageGen += 1;\n        view.page = { state: 'loading', rows: [], hasNext: false, index: 0, cursors: [null], stale: false, message: '' };\n        _paintOperations(view);\n", ""),
    ("        view.pageGen += 1;\n        view.page = {", "        view.page = {"),
    # #1199 React callbacks cannot operate a replacement/current-session mount.
    ("if (_home !== view || !_current(view.ctx) || !view.mount.isConnected) return;", "if (!_current(view.ctx) || !view.mount.isConnected) return;"),
    ("if (_home !== view || !_current(view.ctx) || !view.mount.isConnected) return;", "if (_home !== view || !_current(view.ctx)) return;"),
    ("Object.values(value).forEach(freeze);", ""),
    # #1458 extraction: the Dashboard reads the summary alone; the table, active work and diagnostics belong to Operations.
    ("if (view.mode === OPERATIONS && (resetPage || view.page.index === 0)) jobs.push(", "if (resetPage || view.page.index === 0) jobs.push("),
    ("if (view.mode === OPERATIONS) await _readActive(view, result.data, current);", "await _readActive(view, result.data, current);"),
    ("const regions = view.mode === OPERATIONS ? (", "const regions = false ? ("),
    ("        if (view.mode !== OPERATIONS) return;\n        if (_publish(view)) return;\n        _patch(document.getElementById('dashOperations')", "        if (_publish(view)) return;\n        _patch(document.getElementById('dashOperations')"),
    ("        if (view.mode !== 'dashboard') return;\n        if (external()) { view.cardLimit", "        if (external()) { view.cardLimit"),
    ("        if (view.mode !== OPERATIONS) return;\n        const patch = data.field", "        const patch = data.field"),
    # #1539 R1: a failed or malformed section never takes the healthy Analytics charts with it.
    ("const charts = data ? M().analyticsCharts(data) : [];", "const charts = data ? M().analyticsCharts(data).filter(chart => data.ranking !== null || chart.id === 'ranking') : [];"),
    ("const charts = data ? M().analyticsCharts(data) : [];", "const charts = data ? M().analyticsCharts(data).filter(chart => chart.id !== 'ranking' || Array.isArray(data.distributions?.consolidation?.histogram?.counts)) : [];"),
    ("const charts = data ? M().analyticsCharts(data) : [];", "const charts = data ? M().analyticsCharts(data).filter(chart => data.kpis !== null || chart.id !== 'operations') : [];"),
    ("const charts = data ? M().analyticsCharts(data) : [];", "const charts = data ? M().analyticsCharts(data).filter(chart => data.series !== null || chart.id !== 'ranking') : [];"),
    ("const charts = data ? M().analyticsCharts(data) : [];", "const charts = data ? M().analyticsCharts(data).filter(chart => data.kpis !== null || chart.id !== 'ranking') : [];"),
    # Service diagnostics are administrative: neither painted nor published to a non-administrator.
    ("(_isAdmin(view.ctx.identity) ? { dashService:", "(true ? { dashService:"),
    ("if (!admin && snapshot.summary && snapshot.summary.data) delete snapshot.summary.data.service;", ""),
    ("const admin = _isAdmin(view.ctx.identity);\n        const snapshot", "const admin = true;\n        const snapshot"),
    # The scope in the link: parsed, reported, bounded to the authorized inventory, recorded.
    ("const parsed = operations ? M().parseOperationsQuery(params && params.query)\n            : mode === ANALYTICS || (mode === 'dashboard' && external()) ? M().parseAnalyticsQuery(params && params.query) : null;", "const parsed = null;"),
    (": mode === ANALYTICS || (mode === 'dashboard' && external()) ? M().parseAnalyticsQuery(params && params.query) : null;", ": null;"),
    ("mode, notices: parsed ? _queryNotices(parsed.rejected) : [],", "mode, notices: [],"),
    ("        if (!unknown) return;\n", "        return;\n"),
    ("find(space => space && !known.has(space));", "find(space => false);"),
    ("                _scopeToInventory(view);\n", ""),
    ('        if (view.mode !== OPERATIONS && view.mode !== ANALYTICS && !_fullHome(view)) return;\n        const known', "        if (view.mode !== OPERATIONS) return;\n        const known"),
    ("view.notices = [...view.notices.filter(item => !item.startsWith('The space ')), 'The space in this link is not available to this session: all authorized spaces are shown.'];", "view.notices = view.notices;"),
    ("        _syncUrl(view);\n        _paintFilters(view); _paintSummary(view); _paintOperations(view); _paintNotices(view);", "        _paintFilters(view); _paintSummary(view); _paintOperations(view); _paintNotices(view);"),
    ("        AdminRouter.record(path);", "        void 0;"),
    ("const path = view.mode === OPERATIONS ? M().operationsPath(view.filters, view.table) : M().analyticsPath(view.filters).replace(/^\\/analytics/, view.mode === 'dashboard' ? '/dashboard' : '/analytics');", "const path = M().operationsPath(view.filters, view.table);"),
    ("if ((![OPERATIONS, ANALYTICS].includes(view.mode) && !_fullHome(view)) || _home !== view || typeof AdminRouter.record !== 'function') return;", "if (_home !== view || typeof AdminRouter.record !== 'function') return;"),
    ("if ((![OPERATIONS, ANALYTICS].includes(view.mode) && !_fullHome(view)) || _home !== view || typeof AdminRouter.record !== 'function') return;", "if (![OPERATIONS].includes(view.mode) || _home !== view || typeof AdminRouter.record !== 'function') return;"),
    ("        _syncUrl(view);\n        _requestCycle(view);", "        _requestCycle(view);"),
    ("        view.table = M().normalizeTable({ ...view.table, ...patch });\n        _syncUrl(view);", "        view.table = M().normalizeTable({ ...view.table, ...patch });"),
    ("{ label: 'Operations filters', pristine: M().operationsQuery(view.filters, view.table) === '', disabled: view.refused }", "{ label: 'Filters', pristine: M().operationsQuery(view.filters, view.table) === '', disabled: view.refused }"),
    ("{ label: 'Operations filters', pristine: M().operationsQuery(view.filters, view.table) === '', disabled: view.refused }", "{ label: 'Operations filters', pristine: false }"),
    # Drill-downs open the space's Activity (#2118); only Home and Analytics (#1459) do so.
    ("        if (view.mode !== 'dashboard' && view.mode !== ANALYTICS) return;\n        const path = M().activityHandoff(view.filters, patch);", "        const path = M().activityHandoff(view.filters, patch);"),
    ("        if (view.mode !== 'dashboard' && view.mode !== ANALYTICS) return;\n        const path = M().activityHandoff(view.filters, patch);", "        if (view.mode !== 'dashboard') return;\n        const path = M().activityHandoff(view.filters, patch);"),
    ("const path = M().activityHandoff(view.filters, patch);", "const path = M().activityHandoff(M().defaultFilters(), patch);"),
    # #2118: no space, no destination; a day row carries its own space.
    ("        if (path) AdminRouter.go(path);", "        AdminRouter.go(path || '/operator/operations');"),
    ("        if (range) _handoff({ ...view, filters: { ...view.filters, outcome } }, { range, family, space });", "        if (range) _handoff({ ...view, filters: { ...view.filters, outcome } }, { range, family });"),
    # Local mode: refused up front, from a declared-local caller whose capability is really unavailable.
    ('if ((operations || mode === ANALYTICS || _fullHome(_home)) && _localRefusal(identity)) {', "if (false) {"),
    ('if ((operations || mode === ANALYTICS || _fullHome(_home)) && _localRefusal(identity)) {', "if (operations && _localRefusal(identity)) {"),
    # #1459: Analytics refuses before any read while the identity is unknown.
    ("if ((mode === ANALYTICS || _fullHome(_home)) && !identity.client_name && identity.caller_kind !== 'local_declared') {", "if (false) {"),
    ("        if ((mode === ANALYTICS || _fullHome(_home)) && !identity.client_name && identity.caller_kind !== 'local_declared') {\n            if (_fullHome(_home)) _home.feed = _emptyFeed('unavailable', _localRefusal(identity) ? LOCAL_MESSAGE : 'Identity unavailable.');\n            _home.refused = true;\n", "        if ((mode === ANALYTICS || _fullHome(_home)) && !identity.client_name && identity.caller_kind !== 'local_declared') {\n            if (_fullHome(_home)) _home.feed = _emptyFeed('unavailable', _localRefusal(identity) ? LOCAL_MESSAGE : 'Identity unavailable.');\n"),
    ("return identity.caller_kind === 'local_declared'\n", "return true\n"),
    ("toolCapabilityHint('space_activity_operations', identity).available === false;", "true;"),
    ("const LOCAL_MESSAGE = 'Not available in local mode.';", "const LOCAL_MESSAGE = 'Unavailable.';"),
    # #3099: local mode's hourly refusal is a permanent state of its own, on both local paths.
    ("view.sourceGen++; view.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);", "view.sourceGen++; view.feed = _emptyFeed('unavailable', LOCAL_MESSAGE);"),
    ("if (_fullHome(_home)) _home.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);", "if (_fullHome(_home)) _home.feed = _emptyFeed('unavailable', LOCAL_MESSAGE);"),
    # #698 input validation and permissions.
    # Round 1 F1: a refused (local-mode) view keeps refusing after every control.
    ("    function _setFilters(view, patch, tablePatch = {}) {\n        if (view.refused) return false;\n", "    function _setFilters(view, patch, tablePatch = {}) {\n"),
    ("    function _setTable(view, patch, { reload = true } = {}) {\n        if (view.refused) return;\n", "    function _setTable(view, patch, { reload = true } = {}) {\n"),
    ("    registerAction('dash-retry', withHome(view => {\n        if (view.refused) return;\n", "    registerAction('dash-retry', withHome(view => {\n"),
    ("for a refused view.\n            if (_fullHome(_home)) _home.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);\n            _home.refused = true;\n", "for a refused view.\n            if (_fullHome(_home)) _home.feed = _emptyFeed('local_unavailable', LOCAL_MESSAGE);\n"),
    ("{ label: 'Operations filters', pristine: M().operationsQuery(view.filters, view.table) === '', disabled: view.refused }", "{ label: 'Operations filters', pristine: M().operationsQuery(view.filters, view.table) === '' }"),
    ("if (typeof data.route !== 'string' || !ROUTE_RE.test(data.route)) return;", "if (typeof data.route !== 'string') return;"),
    ("const link = _readOnly(view.ctx.identity) ? '' : '<a class=\"dash-live-link\"", "const link = false ? '' : '<a class=\"dash-live-link\""),
    ("if (details.open) open.add(details.dataset.details); else open.delete(details.dataset.details);", "open.add(details.dataset.details);"),
])
def test_home_budget_and_ownership_guards_are_mutation_proven(tmp_path, old, new):
    source = VIEW.read_text()
    assert source.count(old) == 1, old
    mutant = tmp_path / VIEW.name
    mutant.write_text(source.replace(old, new))
    result = subprocess.run([shutil.which('node'), str(RUNTIME), str(mutant)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0, 'Home mutation survived: ' + old
    assert 'AssertionError' in result.stderr, result.stdout + result.stderr


def test_home_public_metadata_contract_and_timestamp_selector():
    spec = (ROOT / 'docs/MCP_TOOLS_SPEC.md').read_text().split('### `space_list`', 1)[1].split('### `space_info`', 1)[0]
    assert 'include_counts: bool = True' in spec
    for field in ['last_consolidation', 'consolidation_count', 'total_notes_processed']:
        assert field in spec
    assert 'include_counts' in (ROOT / 'README.fr.md').read_text().split('| `space_list`', 1)[1].split('\n', 1)[0]
    css = (ROOT / 'src/live_mem/static/css/admin.css').read_text()
    # #699 removed the promotional hero and its latest-signal line.
    assert '.dash-latest-signal' not in css and '.dash-hero' not in css
    assert '.dash-space-card:first-child' not in css, 'no tile is highlighted for its position'
    assert '.dash-space-card:hover, .dash-space-card:focus-within' in css
