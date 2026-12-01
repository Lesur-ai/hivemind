"""#1518: run the inline transaction/context oracle; mutation proof is focused.

Existing equivalents and the distinct execution condition are recorded in
PLAN-1518. Unchanged #603 legacy assertions remain in their original suite.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'frontend/portal/src/shell/space-base/settings-data.js'


def run(source=SOURCE):
    return subprocess.run([shutil.which('node'), 'tests/js/space_settings_runtime.mjs'], cwd=ROOT,
                          env={**os.environ, 'SETTINGS_MODULE': source.as_uri()}, capture_output=True, text=True)


def test_inline_settings_runtime():
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'space settings runtime: ok' in result.stdout


@pytest.mark.parametrize('before,after', [
    ("backup.status !== 'created'", "false"),
    ("if (current.rules !== state.base)", "if (false)"),
    ("if (!await read()) return { status: 'review' };\n        if (editor.backup)", "if (editor.backup)"),
    ("emit({ backupId: backup.backup_id });\n          if (!await read()) return { status: 'review' };", "emit({ backupId: backup.backup_id });"),
    ("if (editor.backup) {", "if (false) {"),
    ("const live = () => state?.target === editor.target && ctx.isCurrent() && canEditRules(session());", "const live = () => true;"),
    # #2915: the rules editor opens for a local caller through its profile only.
    ("localAllows(identity, 'space_update_rules') || canManageSettings(identity)", "canManageSettings(identity)"),
    ("localAllows(identity, 'space_update_rules') || canManageSettings(identity)", "true"),
    ("localCaller(identity) ? localAllows(identity, 'space_auto_consolidation') : canManageSettings(identity)", "canManageSettings(identity)"),
    ("localCaller(identity) ? localAllows(identity, 'space_auto_consolidation') : canManageSettings(identity)", "localAllows(identity, 'space_auto_consolidation') || canManageSettings(identity) || true"),
    ("if (stored.rules === draft)", "if (false)"),
    ("if (!canReadAccess(session())) return", "if (false) return"),
    ("token.revoked !== true", "true"),
    # #1874/#2121: the scoped ontology reader shared by the contextual Memory Vault and Documents views.
    ("if (r.scope !== undefined && r.scope !== scope || typeof r.content !== 'string')", "if (typeof r.content !== 'string')"),
])
def test_inline_settings_guard_mutation(tmp_path, before, after):
    # Retain relative imports; use a temporary module beside its copied dependency.
    target = tmp_path / 'settings-data.mjs'
    text = SOURCE.read_text()
    assert text.count(before) == 1
    for name in ('recovery.js', 'local-caller.js'):
        text = text.replace(f"'./{name}'", repr((SOURCE.parent / name).as_uri()))
    target.write_text(text.replace(before, after, 1))
    result = run(target)
    assert result.returncode != 0, 'survived: ' + before
    assert 'AssertionError' in result.stderr, result.stderr


def test_same_user_draft_storage_runtime():
    # #1660 gap: account/space isolation and reauthentication storage are not
    # exercised by the transaction-only rules-store harness above.
    result = subprocess.run([shutil.which('node'), 'tests/js/session_drafts_runtime.mjs'],
                            cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Same-user draft scope' in result.stdout


MAINTENANCE = ROOT / 'frontend/portal/src/shell/space-base/maintenance.js'


@pytest.mark.parametrize('before,after', [
    # #1874: each GC proof boundary, the single mutation lane and typed results.
    # The age binding is held twice (cleared on edit, re-checked on use): mutate both together.
    (("|| proof.maxAgeDays !== gcAge(state.age) ||", "||"),
     ("set({ age: String(age), proof: null, scan: null });", "set({ age: String(age), scan: null });")),
    ("!same(proof, identity)", "false"),
    ("if (confirmation !== gcChallenge(proof))", "if (false)"),
    # One mutation lane, held three times since both mutations need a proof: the mutation
    # guard, the proof consumed at start and proofFor's own check. Mutate them together.
    # (Cancelling a pending check at mutation start is unreachable for the same reason:
    # every check start already revokes the proof, so no check is in flight then.)
    ([("if (mutation) return blocked('Another cleanup is still running.');\n    if (!ctx.isCurrent())", "if (!ctx.isCurrent())"),
     ("    scans += 1;\n    set({ proof: null, scan: null, busy: action, receipt: null });", "    scans += 1;\n    set({ scan: null, busy: action, receipt: null });"),
     ("if (!proof || mutation || !same(proof, identity)", "if (!proof || !same(proof, identity)")], None),
    ("if (seq !== scans || mutation || !ctx.isCurrent()) {", "if (false) {"),
    ("      // Starting any check revokes the prior proof before validation or I/O.\n      set({ proof: null });", ""),
    ("|| data.max_age_days === maxAgeDays)", "|| true)"),
    ("delete_only: true,\n        expected_eligible_set_token: proof.token", "delete_only: true,\n        expected_eligible_set_token: 'guess'"),
    # Round 1 (F1): the native contract binds the action to the check and needs the token for both mutations.
    ("delete_only: false,\n        expected_eligible_set_token: proof.token });", "delete_only: false });"),
    (("|| proof.mode !== state.mode) return null;", ") return null;"),
     ("set({ mode, proof: null, scan: null });", "set({ mode, scan: null });")),
    ("const proof = state.mode === 'consolidate' ? proofFor(ctx.identity) : null;", "const proof = proofFor(ctx.identity);"),
    ("const proof = state.mode === 'delete' ? proofFor(ctx.identity) : null;", "const proof = proofFor(ctx.identity);"),
    ("confirm: false, delete_only: mode === 'delete' }", "confirm: false, delete_only: false }"),
    ("&& (data.mode === 'delete_only') === remove) {", ") {"),
    ("&& !['failed', 'dead_letter'].includes(status)) {", ") {"),
    ("if (status === 'waiting' && reason === 'lane_busy') {", "if (false) {"),
    ("  } else if (removed !== null) {\n", "  } else if (false) {\n"),
    # Round 1 (F2): a browser session is refused by the server, so it is never offered the controls.
    ("!!identity && !gcUnavailableToSession(identity)", "!!identity"),
    ("if (!/^\\d+$/.test(text)) return null;", ""),
    ("if (!data || typeof data !== 'object' || data.transport_unconfirmed === true) {", "if (!data) {"),
    ("if (remove && status === 'deleted') {", "if (status === 'deleted' || status === 'ok') {"),
    ("&& status === 'partial' && reason === 'partial_delete'", "&& status === 'never'"),
    ("permitted(identity, 'admin');", "permitted(identity, 'manage');"),
    ("? knownBytes(result.total_size_after) : null,", "? knownBytes(result.total_size_after) : knownBytes(0),"),
])
def test_gc_guard_mutation(tmp_path, before, after):
    text = MAINTENANCE.read_text()
    pairs = before if isinstance(before, list) else (before, after) if isinstance(before, tuple) else ((before, after),)
    for old, new in pairs:
        assert text.count(old) == 1, old
        text = text.replace(old, new, 1)
    target = tmp_path / 'maintenance.mjs'
    # Keep production imports anchored when relocating the mutated module.
    for name in ('settings-data.js', 'recovery.js', 'activity-data.js'):
        text = text.replace(f"'./{name}'", repr((MAINTENANCE.parent / name).as_uri()))
    target.write_text(text)
    result = subprocess.run([shutil.which('node'), 'tests/js/space_settings_runtime.mjs'], cwd=ROOT,
                            env={**os.environ, 'MAINTENANCE_MODULE': target.as_uri()}, capture_output=True, text=True)
    assert result.returncode != 0, 'survived: ' + before
    assert 'AssertionError' in result.stderr, result.stderr


def test_gc_presentation_floor_matches_the_browser_refusal_boundary():
    # #1891 round 1: Settings never offers the cleanup to a signed-in browser session
    # because the server's exposure refuses admin_gc_notes to every browser identity,
    # deployment operators included (it is neither a session maintenance tool nor a
    # browser operator tool). Pin that boundary next to the UI floor that mirrors it.
    from live_mem.auth import context
    from live_mem.tools.exposure import managed_refusal
    assert "export const gcUnavailableToSession = identity => identity?.auth_mode === 'browser';" in MAINTENANCE.read_text()
    for scope in (None, 'deployment_operator'):
        info = dict(type='auth17', mode='browser', user_id='u-1', operator_scope=scope, permissions=['read', 'write', 'manage', 'admin'])
        token = context.current_token_info.set(info)
        try:
            refusal = managed_refusal('admin_gc_notes', space_id='billing-api')
        finally:
            context.current_token_info.reset(token)
        assert refusal and refusal['code'] == 'auth17_session_unavailable' and 'admin_gc_notes' in refusal['message'], (scope, refusal)
    # An admin token, the other supported caller, is not refused at this gate.
    token = context.current_token_info.set(dict(type='token', permissions=['admin']))
    try:
        assert managed_refusal('admin_gc_notes', space_id='billing-api') is None
    finally:
        context.current_token_info.reset(token)
