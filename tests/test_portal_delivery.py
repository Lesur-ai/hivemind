"""Failure-path witnesses for the actual Portal delivery browser harness."""
from pathlib import Path
import shutil
import subprocess


def test_shell_bootstrap_failures_are_owned():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node") or shutil.which("nodejs")
    assert node, "Node.js is required for Portal delivery evidence"
    completed = subprocess.run(
        [node, str(root / "tests/js/portal_delivery_failure_runtime.mjs")],
        cwd=root, capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "navigation and bootstrap failures: owned" in completed.stdout


def test_screen_stylesheets_refine_the_shell_base_after_it():
    # #1621: space.css refines shell.css with equal-specificity rules, so the
    # delivered bundle must emit it after the shell base. Importing a
    # space.css-owning module from space-base once moved it into the
    # shell-space chunk, whose CSS precedes the entry's.
    css = (Path(__file__).resolve().parents[1] / "src/live_mem/static/portal/shell.css").read_text()

    def offset(rule):
        assert css.count(rule) == 1, rule
        return css.index(rule)

    for base, refinement in (
        (".hm-legacy-island{isolation:isolate", ".hm-ds-island,.hm-ds-island>.content{background:"),
        (".hm-space-frame{gap:var(--hm-space-050);min-width:0", ".hm-space-frame{gap:var(--hm-space-150)"),
        (".hm-space-frame-name{color:var(--hm-color-text-default)", ".hm-space-frame-name{font:"),
    ):
        assert offset(base) < offset(refinement), (base, refinement)
