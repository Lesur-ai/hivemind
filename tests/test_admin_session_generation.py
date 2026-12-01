"""Runtime and source contracts for admin browser-session ownership."""

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).parent.parent
API_PATH = ROOT / "src/live_mem/static/js/admin-api.js"
APP_PATH = ROOT / "src/live_mem/static/js/admin-app.js"
# #1195: session generation, the view context and the router live in the host.
HOST_PATH = ROOT / "src/live_mem/static/js/admin/legacy-host.js"
RUNTIME_PATH = ROOT / "tests/js/admin_session_generation_runtime.mjs"


def test_session_generation_runtime_races():
    node = shutil.which("node")
    assert node is not None, "Node.js is required for the session runtime harness"
    completed = subprocess.run(
        [node, str(RUNTIME_PATH), str(API_PATH), str(APP_PATH), str(HOST_PATH)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip() == "admin session generation runtime: ok"


def test_call_tool_401_is_bound_to_request_generation():
    source = API_PATH.read_text(encoding="utf-8")
    assert "const requestSessionGeneration = currentSessionGeneration();" in source
    assert "sessionGenerationIsCurrent(requestSessionGeneration)" in source
    assert "throw new Error('Stale session')" in source


def test_shell_exposes_generation_to_views_and_guards_boot():
    source = HOST_PATH.read_text(encoding="utf-8") + APP_PATH.read_text(encoding="utf-8")
    assert "sessionGeneration: _sessionGeneration" in source
    assert "const sessionGeneration = currentSessionGeneration();" in source
    assert "if (!sessionGenerationIsCurrent(sessionGeneration)) return;" in source


def test_logout_invalidates_before_awaiting_server():
    source = APP_PATH.read_text(encoding="utf-8")
    start = source.index("async function doLogout()")
    end = source.index("// ═══════════════ SIDEBAR", start)
    body = source[start:end]
    assert body.index("showLogin();") < body.index("await adminLogout();")


def test_disabled_login_button_is_enforced_inside_handler():
    source = APP_PATH.read_text(encoding="utf-8")
    start = source.index("async function doLogin()")
    end = source.index("async function doLogout()", start)
    body = source[start:end]
    assert "if (btn.disabled) return;" in body


@pytest.mark.parametrize("guard,replacement", [
    ("if (_headerHealthFlight) return _headerHealthFlight;", "// removed guard"),
    ("{ signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS) }", "{}"),
    ("        if (_currentIdentity.client_name) void refreshHeaderHealth();", "// removed read"),
    ("        void refreshHeaderHealth();", "// removed read"),
    ("if (!sessionGenerationIsCurrent(generation) || ticket !== _headerHealthTicket) return null;", "// removed guard"),
    ("if (!Object.hasOwn(HEALTH_OVERALL, status)) return _healthPill('warn', 'Health unavailable') + time;", "if (!Object.hasOwn(HEALTH_OVERALL, status)) return _healthPill('ok', 'Storage · Inference healthy') + time;"),
    ("health && typeof health.version === 'string' && HEALTH_VERSION_RE.test(health.version)", "health && health.version"),
    ("if (!_publicHealthFlight) {", "if (true) {"),
])
def test_portal_service_probe_guards_are_mutation_proven(tmp_path, guard, replacement):
    source = APP_PATH.read_text(encoding="utf-8")
    assert source.count(guard) == 1
    mutant = tmp_path / "admin-app.js"
    mutant.write_text(source.replace(guard, replacement, 1), encoding="utf-8")
    node = shutil.which("node")
    assert node is not None
    completed = subprocess.run(
        [node, str(RUNTIME_PATH), str(API_PATH), str(mutant), str(HOST_PATH)],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert completed.returncode != 0, f"Runtime did not detect removal of {guard}"
    assert "AssertionError" in completed.stderr, completed.stdout + completed.stderr


@pytest.mark.parametrize("target,guard,replacement", [
    # #2118 router: Operator tools are for operators only; the retired global pages never mount a view.
    ("host", "const READ_ONLY_VIEWS = new Set(['dashboard', 'spaces', 'space-detail', 'analytics']);", "const READ_ONLY_VIEWS = new Set(['dashboard', 'spaces', 'space-detail', 'analytics', 'operator']);"),
    ("host", "const OPERATOR_VIEWS = new Set(['configuration', 'operator']);", "const OPERATOR_VIEWS = new Set(['configuration']);"),
    ("host", "const OPERATOR_VIEWS = new Set(['configuration', 'operator']);", "const OPERATOR_VIEWS = new Set(['operator']);"),
    ("host", "if (OPERATOR_VIEWS.has(matched.view) && _identitySettled() && !identityIsOperator()) return '#/dashboard';", "// removed guard"),
    ("host", "if (OPERATOR_VIEWS.has(matched.view) && _identitySettled() && !identityIsOperator()) return '#/dashboard';", "if (OPERATOR_VIEWS.has(matched.view) && !identityIsOperator()) return '#/dashboard';"),
    ("host", "if (OPERATOR_VIEWS.has(matched.view) && !_identitySettled()) {", "if (false && OPERATOR_VIEWS.has(matched.view) && !_identitySettled()) {"),
    ("host", "if (OPERATOR_VIEWS.has(matched.view) && !_identitySettled()) {", "if (matched.view === 'operator' && !_identitySettled()) {"),
    ("host", "(queryAt < 0 ? raw : raw.slice(0, queryAt)) === '/operator/operations'", "(queryAt < 0 ? raw : raw.slice(0, queryAt)).startsWith('/operator/operations')"),
    ("host", "if (raw === '/operator/backups') return { view: null, params: {}, raw, normalize: '#/spaces' };", "// removed route"),
    ("host", "    if (!spaces || spaces.length !== 1 || !SPACE_ID_RE.test(spaces[0])) return '#/spaces';\n", "    if (!spaces || !spaces.length || !SPACE_ID_RE.test(spaces[0])) return '#/spaces';\n"),
    ("host", "    if (!spaces || spaces.length !== 1 || !SPACE_ID_RE.test(spaces[0])) return '#/spaces';\n", "    if (!spaces || spaces.length !== 1) return '#/spaces';\n"),
    ("host", "    const spaces = query.length <= 1024 ? values('space') : null;\n", "    const spaces = values('space');\n"),
    ("host", "long_document: 'source=documents&family=indexing'", "long_document: 'family=indexing'"),
    ("host", "location.replace(identityIsOperator() ? '#/operator/configuration' : '#/dashboard');", "location.replace('#/operator/configuration');"),
    # #1459: Analytics carries its scope in the fragment and stays open to read-only sessions.
    ("host", "const READ_ONLY_VIEWS = new Set(['dashboard', 'spaces', 'space-detail', 'analytics']);", "const READ_ONLY_VIEWS = new Set(['dashboard', 'spaces', 'space-detail']);"),
    ("host", "(queryAt < 0 ? raw : raw.slice(0, queryAt)) === '/analytics'", "(queryAt < 0 ? raw : raw.slice(0, queryAt)).startsWith('/analytics')"),
    ("host", "return { view: 'analytics', params: { query: queryAt < 0 ? '' : raw.slice(queryAt + 1) }", "return { view: 'analytics', params: { query: queryAt < 0 ? '' : raw.slice(queryAt) }"),
    ("host", "return { view: 'analytics', params: { query: queryAt < 0 ? '' : raw.slice(queryAt + 1) }", "return { view: 'analytics', params: { query: queryAt < 0 ? '' : decodeURIComponent(raw.slice(queryAt + 1)) }"),
    ("host", "    if (!READ_ONLY_VIEWS.has(matched.view)) return '#/dashboard';\n", ""),
    ("host", "            if (location.hash === hash) return;\n", ""),
    ("host", "            else history.pushState(null, '', hash);\n", "            else location.hash = hash;\n"),
    # #1872/F7: direct inspector closing replaces, while filter changes still push.
    ("host", "            if (replace) history.replaceState(null, '', hash);\n", "            if (replace) history.pushState(null, '', hash);\n"),
    ("host", "            current = { ...current, raw: path };\n", ""),
    # #2118 sidebar: Operator tools for settled operator sessions only, entry by entry.
    ("app", "    { name: 'configuration', label: 'Configuration', href: '#/operator/configuration' },\n    { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },",
     "    { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },\n    { name: 'configuration', label: 'Configuration', href: '#/operator/configuration' },"),
    ("app", "    { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },\n", "    { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },\n    { name: 'backups', label: 'Backups', href: '#/operator/backups' },\n"),
    ("app", "const operator = !settled || deploymentIsLocal() || !identityIsOperator() ? []", "const operator = !settled || deploymentIsLocal() ? []"),
    ("app", "const operator = !settled || deploymentIsLocal() || !identityIsOperator() ? []", "const operator = !settled || !identityIsOperator() ? []"),
    ("app", "const operator = !settled || deploymentIsLocal() || !identityIsOperator() ? []", "const operator = deploymentIsLocal() || !identityIsOperator() ? []"),
    # #1459: Analytics follows the settled session; unsettled or wiped sessions keep Home and Spaces only.
    ("app", "    if (settled) primary.push(NAV_ANALYTICS);\n", "    primary.push(NAV_ANALYTICS);\n"),
    ("app", "    if (settled) primary.push(NAV_ANALYTICS);\n", ""),
    ("app", "let primary = !settled ? NAV_PRIMARY.filter(item => ['dashboard', 'spaces'].includes(item.name)) : readOnly", "let primary = readOnly"),
    ("app", ": readOnly ? NAV_OPERATOR.filter(item => BROWSER_OPERATOR_VIEWS.has(item.name)) : NAV_OPERATOR;", ": readOnly ? [] : NAV_OPERATOR;"),
    ("app", ": readOnly ? NAV_OPERATOR.filter(item => BROWSER_OPERATOR_VIEWS.has(item.name)) : NAV_OPERATOR;", ": NAV_OPERATOR;"),
    ("app", "if (operatorGroup) operatorGroup.hidden = !operator.length;", "if (operatorGroup) operatorGroup.hidden = false;"),
    ("app", "if (operatorGroup) operatorGroup.hidden = !operator.length;", "if (operatorGroup) operatorGroup.hidden = readOnly;"),
])
def test_operations_navigation_guards_are_mutation_proven(tmp_path, target, guard, replacement):
    paths = {"host": HOST_PATH, "app": APP_PATH}
    source = paths[target].read_text(encoding="utf-8")
    assert source.count(guard) == 1, guard
    mutant = tmp_path / paths[target].name
    mutant.write_text(source.replace(guard, replacement, 1), encoding="utf-8")
    node = shutil.which("node")
    assert node is not None
    app, host = (mutant, HOST_PATH) if target == "app" else (APP_PATH, mutant)
    completed = subprocess.run(
        [node, str(RUNTIME_PATH), str(API_PATH), str(app), str(host)],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert completed.returncode != 0, f"Runtime did not detect the mutation of {guard!r}"
    assert "AssertionError" in completed.stderr, completed.stdout + completed.stderr
