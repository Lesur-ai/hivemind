"""#603 — review rule changes with a diff and a backup before saving.

Contract: Portal design §17.9 (private design source). The node:vm runtime
drives the real Space Detail view; each guard below is mutation-proven.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIEW_PATH = ROOT / "src/live_mem/static/js/admin/views-space-detail.js"
RUNTIME_PATH = ROOT / "tests/js/admin_space_rules_review_runtime.mjs"


def _node() -> str:
    node = shutil.which("node") or shutil.which("nodejs")
    assert node is not None, "Node.js is required for the rules review proof"
    return node


def _run(view: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_node(), str(RUNTIME_PATH), str(view)],
        cwd=ROOT, check=False, capture_output=True, text=True,
    )


def test_rules_review_runtime_passes() -> None:
    completed = _run(VIEW_PATH)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "admin space rules review runtime: ok" in completed.stdout


@pytest.mark.parametrize("old,new", [
    # A failed or unrecognised backup must stop the save.
    ("if (backup.status !== 'created') {", "if (false) {"),
    # Concurrent changes must force a new review.
    ("if (current.rules === editor.base) return true;", "return true;"),
    # The first re-read happens before any backup or save.
    ("if (!(await rulesBaseIsCurrent(view, editor))) return false;\n        const backupRequested",
     "const backupRequested"),
    # The second re-read happens between the backup and the save.
    ("if (!(await backUpBeforeRules(view, editor))) return false;\n            if (!(await rulesBaseIsCurrent(view, editor))) return false;",
     "if (!(await backUpBeforeRules(view, editor))) return false;"),
    # Opting out is the only way to skip the backup.
    ("if (backupRequested) {", "if (false) {"),
    # A stale continuation never saves.
    ("if (!guarded(view, epochAtCall)) return false;\n        if (!rulesEditorLive(view, editor)) return false;\n        if (rulesOutcomeUnconfirmed(backup)) {", "if (rulesOutcomeUnconfirmed(backup)) {"),
    ("if (!rulesEditorLive(view, editor)) return false;\n        if (!current ||", "if (!current ||"),
    # A failed backup is never treated as success.
    ("if (!(await backUpBeforeRules(view, editor))) return false;\n            if", "await backUpBeforeRules(view, editor);\n            if"),
    # Diff cells are escaped text, never markup.
    ('<span class="sr-only">${kind}: </span>${safe(text)}</span>', '<span class="sr-only">${kind}: </span>${text}</span>'),
    ('<span class="sd-diff-text">${safe(row.right)}</span>', '<span class="sd-diff-text">${row.right}</span>'),
    ('<span class="sd-diff-text">${safe(row.left)}</span>', '<span class="sd-diff-text">${row.left}</span>'),
    # Nothing to save means no request.
    ("if (draft === editor.base) return rulesEditorFailure", "if (false) return rulesEditorFailure"),
    # Added and removed counts are exact.
    ("removed += dels.length; added += adds.length;", "removed += dels.length; added += dels.length;"),
    # Removed and added lines of a changed run are paired side by side.
    ("if (ops[k][0] === 'del') dels.push(ops[k][1]); else adds.push(ops[k][2]);", "if (ops[k][0] === 'del') dels.push(ops[k][1]); else { adds.push(ops[k][2]); k++; break; }"),
    # A refused or unconfirmed save is reconciled by reading the stored rules (R1-F2).
    ("return reconcileRulesWrite(view, editor, draft, backupRequested, result);",
     "return rulesEditorFailure(view, editor, 'The rules were not saved', 'The stored rules are unchanged.', result && result.message);"),
    ("        if (stored.rules === draft) {", "        if (false) {"),
    ("        if (stored.rules === editor.base) {", "        if (true) {"),
    ("if (!stored || stored.status !== 'ok' || typeof stored.rules !== 'string') {\n            return rulesEditorFailure(view, editor, 'Save outcome unknown'",
     "if (!stored) {\n            return rulesEditorFailure(view, editor, 'Save outcome unknown'"),
    # A lost backup response is not reported as a failed backup (R1-F2 sibling).
    ("return !result || result.transport_unconfirmed === true;", "return !result;"),
    # The editor stays manage-only.
    ("if (readOnlySession(view) || !hasPermission(view, 'manage')", "if (readOnlySession(view)"),
])
def test_rules_review_guards_are_mutation_proven(tmp_path: Path, old: str, new: str) -> None:
    source = VIEW_PATH.read_text(encoding="utf-8")
    assert source.count(old) == 1, old
    mutant = tmp_path / "views-space-detail.js"
    mutant.write_text(source.replace(old, new, 1), encoding="utf-8")
    completed = _run(mutant)
    assert completed.returncode != 0, "rules review mutation survived: " + old
    assert "AssertionError" in completed.stderr
