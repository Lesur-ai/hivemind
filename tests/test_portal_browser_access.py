"""#3290: run the Portal's shared browser-read oracle; mutation proof is focused.

Existing equivalents and the gap are recorded in PLAN-3290 section 7: no
other harness loads `browserAccess.js`.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / 'frontend/portal/src/shell'
MODULES = {'browserAccess.js': 'BROWSER_ACCESS_MODULE', 'accessInventory.js': 'ACCESS_INVENTORY_MODULE'}


def run(**modules):
    return subprocess.run([shutil.which('node'), 'tests/js/browser_access_runtime.mjs'], cwd=ROOT,
                          env={**os.environ, **modules}, capture_output=True, text=True, timeout=30)


def test_browser_access_runtime():
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'browser access runtime: ok' in result.stdout


@pytest.mark.parametrize('name,before,after', [
    # The message follows the error code before the status, on every path.
    ('browserAccess.js', "|| CODE_MESSAGES[code] ||", "||"),
    # A body truncated by Core's response ceiling is a capacity refusal, never data.
    ('browserAccess.js', "if (cut || result?._truncated === true) {", "if (false) {"),
    ('browserAccess.js', "if (cut || result?._truncated === true) {", "if (result?._truncated === true) {"),
    ('browserAccess.js', "if (cut || result?._truncated === true) {", "if (cut) {"),
    ('browserAccess.js', "const code = cut || detail?._truncated === true ? 'control_capacity' : detail?.error;", "const code = detail?.error;"),
    # The personal content reader keeps its own wording.
    ('browserAccess.js', "PATH_CODE_MESSAGES[route]?.[code] ||", ""),
    # #3124: a 429 write is a refusal with the rate-limit wording; a 429 read is not refused.
    ('browserAccess.js', " || (rateLimited && body !== undefined);", ";"),
    ('browserAccess.js', " || (rateLimited && body !== undefined);", " || rateLimited;"),
    ('browserAccess.js', "const rateLimited = response.status === 429;", "const rateLimited = false;"),
    ('browserAccess.js', "/^\\d{1,5}$/.test(wait || '')", "false"),
    # Every grant page is read, from the cursor the server names.
    ('accessInventory.js', "while (cursor !== null) {", "while (false) {"),
    ('accessInventory.js', "encodeURIComponent(cursor)", "cursor"),
    # A page that does not advance ends the read; a lost session is not swallowed.
    ('accessInventory.js', "if (!rows.length || (next !== null && next <= cursor)) break;", ""),
    ('accessInventory.js', "if (failure.sessionLost || signal?.aborted) throw failure;", ""),
    # Review R1-F1: on-demand rights name their agent safely, and a missing list is never read as "no access".
    ('accessInventory.js', "encodeURIComponent(agentId)", "agentId"),
    ('accessInventory.js', "if (!Array.isArray(result?.effective_rights)) throw new Error('The agent’s rights could not be read.');", ""),
])
def test_browser_access_guard_mutation(tmp_path, name, before, after):
    # Retain relative imports: the temporary module names its neighbours by file URL.
    target = tmp_path / name.replace('.js', '.mjs')
    text = (SHELL / name).read_text()
    assert text.count(before) == 1, before
    for neighbour in ('stepUp.js', 'browserAccess.js'):
        text = text.replace(f"'./{neighbour}'", repr((SHELL / neighbour).as_uri()))
    target.write_text(text.replace(before, after, 1))
    result = run(**{MODULES[name]: target.as_uri()})
    assert result.returncode != 0, 'survived: ' + before
    assert 'AssertionError' in result.stderr or 'ERR_ASSERTION' in result.stderr, result.stderr
