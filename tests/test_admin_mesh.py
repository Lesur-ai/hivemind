# -*- coding: utf-8 -*-
"""P10-4 (#192) Mesh view — source contract pins and runtime regression proof."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
VIEW_PATH = ROOT / "src/live_mem/static/js/admin/views-mesh.js"
APP_PATH = ROOT / "src/live_mem/static/js/admin-app.js"
# #1195: the hash router is owned by the legacy host; nav gating stays in the app.
HOST_PATH = ROOT / "src/live_mem/static/js/admin/legacy-host.js"
API_PATH = ROOT / "src/live_mem/static/js/admin-api.js"
HTML_PATH = ROOT / "src/live_mem/static/admin-react.html"
RUNTIME_PATH = ROOT / "tests/js/admin_mesh_runtime.mjs"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_view_registers_both_mesh_routes() -> None:
    source = _read(VIEW_PATH)
    assert "AdminViews.register('mesh', render)" in source
    assert "AdminViews.register('mesh-detail', render)" in source


def test_view_validates_space_id_before_dispatching_detail() -> None:
    # #1875: #/mesh/<space-id> selects a space in the workspace; an invalid
    # id is refused before its only space-scoped read (members).
    source = _read(VIEW_PATH)
    workspace = source[source.index("function renderWorkspace("):source.index("function encodeInvitationCode")]
    assert "SPACE_ID_RE.test(view.spaceId)" in workspace
    assert workspace.index("SPACE_ID_RE.test(view.spaceId)") < workspace.index("loadMembers(view.spaceId, epoch)")
    selected = source[source.index("function selectedModel("):source.index("function dialogModel(")]
    assert "if (!SPACE_ID_RE.test(spaceId)) return { spaceId, invalid: true };" in selected


def test_view_never_calls_mesh_admin_tools_via_calltool_funnel() -> None:
    # mesh_admin.py's own docstring: "never an MCP mesh_* tool" — the console
    # must consume /api/admin/mesh/* directly, not the /api/tool funnel.
    source = _read(VIEW_PATH)
    # The one legitimate /api/tool call: Join's create-on-accept target (#604).
    assert "callTool('space_create'" in source
    assert "callTool('space_list'" not in source
    assert "callTool('mesh" not in source


def test_view_gates_admin_before_any_network_call() -> None:
    # One render path serves #/mesh and #/mesh/<space-id> since #1875.
    source = _read(VIEW_PATH)
    workspace = source[source.index("function renderWorkspace("):source.index("function encodeInvitationCode")]
    assert "isAdmin(state.identity)" in workspace
    assert workspace.index("isAdmin(state.identity)") < workspace.index("loadStatus(epoch)")


def test_router_wires_mesh_routes_and_nav_gating() -> None:
    source = _read(HOST_PATH) + "\n" + _read(APP_PATH)
    assert "raw === '/mesh'" in source
    assert "_matchMeshDetail(segments[1], raw)" in source
    assert "function _refreshMeshNav(" in source
    probe = source[source.index("async function _refreshMeshNav("):]
    assert "meshAdminAvailability()" in probe
    assert "meshAdminStatus()" not in probe.split("\n}", 1)[0]
    # Nav must be probed only when the session already resolves admin, and the
    # sidebar item must be ABSENT (never a disabled control) otherwise.
    assert "isAdmin" in source[source.index("function _refreshMeshNav("):]


def test_admin_api_exposes_a_direct_rest_client_not_calltool() -> None:
    source = _read(API_PATH)
    assert "async function meshAdminAvailability()" in source
    assert "_meshFetch('availability')" in source
    assert "async function meshAdminStatus()" in source
    assert "async function meshAdminMembers(" in source
    assert "async function meshAdminAction(" in source
    assert "/api/admin/mesh/" in source
    assert "confirm: true" in source


def test_portal_root_loads_the_mesh_view_script() -> None:
    assert '<script src="/static/js/admin/views-mesh.js"></script>' in _read(HTML_PATH)


def test_mesh_runtime_scenarios_pass() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("Node.js runtime unavailable; source contract pins remain")
    completed = subprocess.run(
        [node, str(RUNTIME_PATH), str(VIEW_PATH)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "admin mesh runtime: ok" in completed.stdout


def test_mesh_runtime_kills_readiness_and_stale_guard_mutants(tmp_path: Path) -> None:
    """The runtime must fail if any client-side fail-closed guard is weakened."""

    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("Node.js runtime unavailable; source contract pins remain")
    source = _read(VIEW_PATH)

    token_guard = "\n            && SOURCE_STATE_TOKEN_RE.test(entry.state_token)"
    coherence_guard = "\n            && sourceReadinessIsCoherent(entry)"
    string_projection = """            if (typeof item !== 'string' || !SPACE_ID_RE.test(item)) return;
            const spaceId = item;"""
    object_projection = """            const spaceId = typeof item === 'string'
                ? item
                : (item && typeof item.space_id === 'string' ? item.space_id : '');
            if (!SPACE_ID_RE.test(spaceId)) return;"""
    close_guard = """        if (!state.dialog || (record && state.dialog !== record)) return;
        _modalGen += 1;"""
    prepare_guard = "if (prepareContextIsStale(ctx)) return false;"

    mutants = {
        "token-format": source.replace(token_guard, "", 1),
        "semantic-coherence": source.replace(coherence_guard, "", 1),
        "string-only-eligible-ids": source.replace(string_projection, object_projection, 1),
        "explicit-close-generation": source.replace(
            close_guard, "        if (!state.dialog || (record && state.dialog !== record)) return;", 1),
    }
    last_prepare_guard = source.rfind(prepare_guard)
    assert last_prepare_guard >= 0
    mutants["post-await-prepare-guard"] = (
        source[:last_prepare_guard]
        + "/* mutant removed post-await preparation guard */"
        + source[last_prepare_guard + len(prepare_guard):]
    )

    # #604 Join guards: watch bound/staleness/single enrollment, latest-code
    # review, signed target, preview shape and secret, create-before-accept.
    join_mutations = {
        "join-watch-deadline": ("if (next > w.deadline) {", "if (false) {"),
        "join-enroll-in-flight": (
            "if (joinWatchIsStale(w) || w.inFlight || w.enrollStarted) return;",
            "if (joinWatchIsStale(w) || w.inFlight) return;"),
        "join-latest-code": (
            "if (!codeEl || !res || ctx.preview.code !== codeEl.value || !joinActionable(ctx)) {",
            "if (!codeEl || !res || !joinActionable(ctx)) {"),
        "join-signed-target": (
            "const targetSpaceId = res.target.space_id;",
            "const targetSpaceId = 'untrusted-prefill';"),
        "join-preview-shape": ("|| t.space_id !== p.space_id", ""),
        "join-preview-secret": (
            "meshAdminInvitationPreview(parsed.invitation, parsed.source_endpoint)",
            "meshAdminInvitationPreview(parsed.invitation, parsed.source_endpoint, parsed.secret)"),
        "join-create-before-accept": ("if (!createdOk) {", "if (false) {"),
        "join-no-delete-claim": (
            "was created and is still blank; it was not deleted. ${message} The review below",
            "was removed. ${message} The review below"),
        # Round-1 ledger: R1-F1 frozen retry scopes, R1-F2 refresh on close.
        "join-retry-frozen-scopes": (
            "? res.target.requested_scopes.slice()", "? ['read']"),
        "join-retry-scope-shape": ("|| !t.requested_scopes.includes('read')", ""),
        # A late Accept must still refresh Mesh after leaving the page.
        "join-refresh-after-in-flight-accept": (
            "                if (ctx.dismissed) refreshAfterJoinDismissal(ctx);\n                return false;",
            "                return false;"),
        "invitation-close-refresh": (
            "&& state.sessionGeneration === shownAt.generation) AdminRouter.refresh();",
            "&& state.sessionGeneration === shownAt.generation) void 0;"),
        # Round-4 ledger: uncertain outcomes are reported as unconfirmed.
        "join-unconfirmed-transport": (
            "if (!res || res.transport_unconfirmed === true) return 'no confirmed response';",
            "if (!res) return 'no confirmed response';"),
        "join-detached-create-uncertain-reported": (
            "                    reportDetachedJoin(ctx, 'warn', createOutcome);\n",
            "                    if (createdOk) reportDetachedJoin(ctx, 'warn', createOutcome);\n"),
        "join-uncertain-accept-rereviewed": (
            "            requestJoinPreview(ctx);\n            return false;\n        } finally {",
            "            return false;\n        } finally {"),
        # Round-5 ledger: no negative outcome asserted after a mutating error.
        "join-enroll-negative-claim": (
            "setJoinStep('meshJoinAcks', 'Acknowledgements: not confirmed');",
            "setJoinStep('meshJoinAcks', 'Acknowledgements: not sent');"),
        "join-accept-may-be-recorded": (
            "; the pairing may have been recorded.`;", ".`;"),
        "join-create-failure-rereviewed": (
            "                    setJoinError('meshAccErr', `${createOutcome} The review below shows its current state.`);\n                    requestJoinPreview(ctx);\n",
            "                    setJoinError('meshAccErr', `${createOutcome} The review below shows its current state.`);\n"),
        # Round-3 ledger: dismissal during enrollment / during space creation.
        "join-watch-refresh-after-enroll": (
            "            if (w.dismissed) refreshAfterWatchDismissal(w);\n            return;",
            "            return;"),
        "join-detached-outcome-reported": (
            "            showToast(kind, message);\n", "            void kind;\n"),
        "join-detached-create-never-accepts": (
            "                if (ctx.dismissed || joinContextIsStale(ctx)) {\n                    // Detached while creating",
            "                if (false) {\n                    // Detached while creating"),
        # The new page has a second ownership boundary beyond hash/session
        # teardown. Skip each predicate as a whole to prove late replies fail
        # closed even when the browser event never ran.
        "join-form-staleness": (
            """function joinContextIsStale(ctx) {
        return _joinFormContext !== ctx
            || ctx.pageGeneration !== _joinPageGeneration
            || !isJoinRouteCurrent()
            || AdminRouter.epoch !== ctx.epoch
            || !joinSessionCurrent(ctx)
            || state.sessionGeneration !== ctx.sessionGeneration
            || state.statusGeneration !== ctx.statusGeneration
            || !meshAvailableNow();
    }""",
            "function joinContextIsStale(ctx) { return false; }"),
        "join-watch-staleness": (
            """function joinWatchIsStale(w) {
        return w.done
            || _activeJoinWatch !== w
            || w.pageGeneration !== _joinPageGeneration
            || !isJoinRouteCurrent()
            || AdminRouter.epoch !== w.epoch
            || !joinSessionCurrent(w)
            || !document.getElementById('meshJoinWait');
    }""",
            "function joinWatchIsStale(w) { return false; }"),
        "join-render-page-clear": (
            "    function render(contentEl, params, ctx) {\n        clearJoinPageState();",
            "    function render(contentEl, params, ctx) {\n        // mutant: retain prior page state"),
    }
    # #1875 workspace guards: click-time re-checks, the one-time secret,
    # members positive match, unhealthy sequencing and dialog ownership.
    join_mutations.update({
        "workspace-action-click-time-availability": (
            """        if (!meshAvailableNow()) {
            setDialogError(record, 'Mesh became unavailable while this dialog was open — refresh and try again.');
            return false;
        }
        if (record.typed""",
            "        if (record.typed"),
        "workspace-create-click-time-availability": (
            """        if (state.dialog !== record) return false;
        if (!meshAvailableNow()) {
            setDialogError(record, 'Mesh became unavailable while this dialog was open — refresh and try again.');
            return false;
        }""",
            "        if (state.dialog !== record) return false;"),
        "workspace-typed-confirmation": (
            "if (record.typed && values.typed !== record.typed) {", "if (false) {"),
        "workspace-secret-holder-zeroed": (
            "        function destroySecret() {\n            holder.value = '';",
            "        function destroySecret() {"),
        "workspace-secret-node-cleared": (
            "            if (codeEl) codeEl.textContent = '';\n            codeEl = null;\n            record.locked = false;",
            "            codeEl = null;\n            record.locked = false;"),
        "workspace-members-positive-match": (
            "state.members[spaceId] = (res && res.status === 'ok')",
            "state.members[spaceId] = (res && res.status !== 'error')"),
        "workspace-readiness-gate-on-create": (
            "canCreate: available && !readinessUnavailable,", "canCreate: available,"),
        "workspace-unhealthy-members-sequenced": (
            "if (view.spaceId === null || !SPACE_ID_RE.test(view.spaceId) || !meshAvailable(state.status)) return;",
            "if (view.spaceId === null || !SPACE_ID_RE.test(view.spaceId)) return;"),
        "workspace-locked-dialog-survives-refresh": (
            "if (state.dialog && !sameRouteUnderLock(state.dialog)) destroyDialog();",
            "if (state.dialog) destroyDialog();"),
        "workspace-disposed-mount-closes-dialog": (
            "if (state.dialog && !sameRouteUnderLock(state.dialog)) destroyDialog();",
            "if (false) destroyDialog();"),
        # Round-1 ledger R1-F1: one display only. The lock follows session
        # continuity (activity renewal), and a route exit destroys the code.
        "workspace-route-exit-keeps-locked-dialog": (
            """        return !!(record.locked && record.navLock && _navLock === record.navLock
            && _navLockSessionCurrent(record.navLock) && location.hash === record.navLock.hash);""",
            "        return !!record.locked;"),
        "workspace-nav-lock-reference-identity": (
            "        return !_sessionEnded(lock.session)\n            && state.sessionGeneration === lock.sessionGeneration;",
            "        return _sessionIdentity() === lock.session\n            && state.sessionGeneration === lock.sessionGeneration;"),
        "workspace-create-reference-identity": (
            "            || _sessionEnded(ctx.sessionIdentity)\n            || !_navLockSessionCurrent(navLock);",
            "            || _sessionIdentity() !== ctx.sessionIdentity\n            || !_navLockSessionCurrent(navLock);"),
        "workspace-session-change-destroys-dialog": (
            "    document.addEventListener('portal:session-generation-change', () => destroyDialog());", ""),
        "workspace-create-needs-eligible-source": (
            "record.confirm = sources.length ? values => onCreateInvitationConfirm(record, values || {}) : null;",
            "record.confirm = values => onCreateInvitationConfirm(record, values || {});"),
    })
    for name, (old, new) in join_mutations.items():
        assert source.count(old) == 1, f"{name} anchor must be unique"
        mutants[name] = source.replace(old, new, 1)

    for name, mutant in mutants.items():
        assert mutant != source, f"{name} mutation did not apply"
        mutant_path = tmp_path / f"views-mesh-{name}.js"
        mutant_path.write_text(mutant, encoding="utf-8")
        completed = subprocess.run(
            [node, str(RUNTIME_PATH), str(mutant_path)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        assert completed.returncode != 0, f"runtime survived {name} mutant"
