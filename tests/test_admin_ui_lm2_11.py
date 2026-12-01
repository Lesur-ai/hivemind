"""LM2-11 capability split for the admin console's Spaces creation.

Static pins make each policy branch mutation-visible. A dependency-free Node
VM harness exercises the shipped module and records its actual tool calls for
write/manage identities. The token-administration cases left with the legacy
token UI (#1740). Create space is one DS dialog drawn by the React entry from the
controller's snapshot (#1876); its guards live in the controller.
"""

from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).parent.parent
SPACES = ROOT / "src/live_mem/static/js/admin/views-spaces.js"
RUNTIME = ROOT / "tests/js/admin_spaces_roles_runtime.mjs"
CREATE_RECOVERY_RUNTIME = ROOT / "tests/js/admin_space_create_recovery_runtime.mjs"
SPACES_VIEW = ROOT / "frontend/portal/src/shell/SpacesView.jsx"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _body(source: str, name: str) -> str:
    match = re.search(rf"(?:async )?function {re.escape(name)}\([^)]*\)\s*\{{", source)
    assert match, f"function {name} not found"
    next_top = re.search(
        r"\n    (?:async )?function |\n    registerAction\(|\n    AdminViews\.",
        source[match.end() :],
    )
    end = match.end() + next_top.start() if next_top else len(source)
    return source[match.start() : end]


class TestSpacesCreateGate:
    def test_header_and_empty_state_ctas_require_manage(self):
        source = _read(SPACES)
        view = _read(SPACES_VIEW)
        assert "canCreate: _canCreate(_identity)," in source
        # #2878: only a local deployment widens the gate; otherwise it is exactly the manage check.
        assert "return _localDeployment() || _hasManage(identity);" in _body(source, "_canCreate")
        assert "typeof deploymentIsLocal === 'function' && deploymentIsLocal()" in _body(source, "_localDeployment")
        assert "_canCreate(_identity)" in _body(source, "_renderBody")
        # The retired legacy renderer offers no second creation flow.
        assert "spaces-open-create" not in _body(source, "render")
        assert "spaces-open-create" not in _body(source, "_renderBody")
        launchers = [line for line in view.splitlines() if '<Button' in line and 'data-action="spaces-open-create"' in line]
        assert len(launchers) == 2 and all("s.canCreate ?" in line for line in launchers)

    def test_forged_create_action_and_submit_both_fail_closed(self):
        source = _read(SPACES)
        opened = _body(source, "_openCreate")
        assert opened.index("if (!_canCreate(_liveIdentity()))") < opened.index(
            "const state = _create = {"
        )
        submit = _body(source, "_submitCreate")
        assert "if (!_canCreate(_liveIdentity()))" in submit
        assert submit.index("if (!_canCreate(_liveIdentity()))") < submit.index(
            "await _sendCreate("
        )
        assert "callTool('space_create'" not in submit
        assert source.count("callTool('space_create'") == 1

    def test_partial_space_creation_keeps_values_and_reports_typed_recovery(self):
        source = _read(SPACES)
        send = _body(source, "_sendCreate")
        retry = _body(source, "_retryCreate")
        assert "resp.status === 'partial'" in send
        assert "resp.recovery_required === true" in send
        assert "retrySafeText: String(recovery.retry_safe)" in send
        assert "String(recovery.action ?? '')" in send
        assert "grantRecoveryIsCliOnly: action.includes('recover_access_grants=True')" in send
        assert "state.phase = 'recovery'" in send
        assert "_completeCreate()" in send
        assert "showToast('ok', 'Space created')" in _body(source, "_completeCreate")
        assert send.index("resp.status === 'created'") < send.index(
            "resp.status === 'partial'"
        )
        partial_branch = send[send.index("resp.status === 'partial'") :]
        assert "showToast('ok'" not in partial_branch
        assert "retrySafe !== true" in retry
        assert "await _sendCreate(state, state.attempt)" in retry
        # Nothing in the dialog flow sends grant recovery, deletes or rolls back.
        flow = send + retry + _body(source, "_submitCreate") + _body(source, "_applyCreateSettings")
        assert "recover_access_grants:" not in flow and "space_delete" not in flow

    def test_dialog_states_the_recovery_boundary_and_locks_unsafe_retry(self):
        view = _read(SPACES_VIEW)
        assert "Grant-recovery retry is MCP/CLI-only. This console never sends recover_access_grants." in view
        assert "No automatic cleanup or rollback was performed." in view
        assert "Identical manual retry is permitted; no automatic retry was made." in view
        assert "recovery.retry_safe:" in view and "recovery.action:" in view
        assert "Admin recovery required" in view
        assert "recovery.retrySafe\n        ? <Button" in view

    def test_create_recovery_boundary_runtime_is_mutation_proven(
        self, tmp_path: Path
    ):
        node = shutil.which("node") or shutil.which("nodejs")
        if node is None:
            pytest.skip("Node.js runtime unavailable; source contract remains pinned")

        def run(subject: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [node, str(CREATE_RECOVERY_RUNTIME), str(subject)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

        completed = run(SPACES)
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert "admin space create recovery runtime: ok" in completed.stdout

        source = _read(SPACES)
        flag = "grantRecoveryIsCliOnly: action.includes('recover_access_grants=True'),"
        assert source.count(flag) == 1
        mutant_path = tmp_path / "views-spaces-without-recovery-boundary.js"
        mutant_path.write_text(
            source.replace(flag, "grantRecoveryIsCliOnly: false,", 1),
            encoding="utf-8",
        )
        mutant = run(mutant_path)
        assert mutant.returncode != 0, (
            "runtime must kill removal of the recovery-boundary flag"
        )


def test_admin_spaces_roles_node_runtime():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    result = subprocess.run(
        [node, str(RUNTIME), str(SPACES)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "admin spaces roles runtime: ok" in result.stdout


def test_space_create_guards_runtime_kills_every_branch_mutant(
    tmp_path: Path,
):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    source = _read(SPACES)
    retry_guard = "state.recovery?.retrySafe !== true || "
    safe_flag = "retrySafe: recovery.retry_safe === true,"
    pending_guard = "if (!_create || _create !== state || state.phase !== 'form') return;"
    id_guard = "if (live() && _create && _create.id === id) void _submitCreate"
    manage_guard = "if (!_canCreate(_liveIdentity())) { fail("
    # #2878: the local widening is mutation-visible both ways.
    local_branch = "return _localDeployment() || _hasManage(identity);"
    local_context = "return typeof deploymentIsLocal === 'function' && deploymentIsLocal();"
    for needle in (retry_guard, safe_flag, pending_guard, id_guard, manage_guard, local_branch, local_context):
        assert source.count(needle) == 1, needle
    mutants = {
        "unsafe-retry-left-enabled.js": source.replace(retry_guard, "", 1),
        "safe-flag-inverted.js": source.replace(
            safe_flag, "retrySafe: recovery.retry_safe !== true,", 1
        ),
        "duplicate-submission-allowed.js": source.replace(
            pending_guard, "if (!_create || _create !== state) return;", 1
        ),
        "old-dialog-id-accepted.js": source.replace(
            id_guard, "if (live() && _create) void _submitCreate", 1
        ),
        "manage-check-removed.js": source.replace(
            manage_guard, "if (false) { fail(", 1
        ),
        "local-deployment-ignored.js": source.replace(
            local_branch, "return _hasManage(identity);", 1
        ),
        "every-deployment-treated-as-local.js": source.replace(
            local_context, "return true;", 1
        ),
    }

    for filename, mutant in mutants.items():
        assert mutant != source, filename
        subject = tmp_path / filename
        subject.write_text(mutant, encoding="utf-8")
        result = subprocess.run(
            [node, str(RUNTIME), str(subject)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0, f"runtime survived {filename}"
