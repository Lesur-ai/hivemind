"""Bound the ontology preview and mutation-prove parsing safeguards."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARSER = ROOT / 'src/live_mem/static/js/admin/ontology.js'
HARNESS = ROOT / 'tests/js/admin_ontology_782_parser.mjs'


def run_parser(path):
    return subprocess.run([shutil.which('node'), str(HARNESS), str(path)], cwd=ROOT, capture_output=True, text=True)


def test_ontology_parser_shipped_definitions_and_unsafe_inputs():
    result = run_parser(PARSER)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('old,new,oracle', [
    ('content.length > MAX_BYTES', 'false', 'reject size'),
    ('new TextEncoder().encode(content).length > MAX_BYTES', 'false', 'reject utf8 bytes'),
    ('++depth > MAX_DEPTH', '++depth > 10000', 'reject depth'),
    ('++nodes > MAX_NODES', '++nodes > 10000', 'reject nodes'),
    ('state.anchor !== null', 'false', 'reject anchor'),
    ("!['?', '!'].includes(state.tag)", 'false', 'reject tag'),
    ("key === '<<'", 'false', 'reject merge'),
    ('!scalar(data[key])', 'false', 'reject identity'),
    ('!record(item)', 'false', 'reject types'),
    ('!scalar(item[field])', 'false', 'reject nested description'),
    ('!item.examples.every(scalar)', 'false', 'reject examples'),
])
def test_parser_guards_are_mutation_proven(tmp_path, old, new, oracle):
    source = PARSER.read_text()
    assert source.count(old) == 1
    # Size/node/depth have both admission and post-parse guards; disabling just
    # one must still be safe. Exercise the guard class by removing its siblings.
    if oracle == 'reject size':
        source = source.replace('new TextEncoder().encode(content).length > MAX_BYTES', 'false')
    if oracle == 'reject nodes':
        source = source.replace('++count > MAX_NODES', '++count > 10000')
    if oracle == 'reject depth':
        source = source.replace('level > MAX_DEPTH', 'level > 10000')
    mutant = tmp_path / 'ontology.js'
    mutant.write_text(source.replace(old, new))
    result = run_parser(mutant)
    assert result.returncode != 0, 'parser mutation survived: ' + old
    assert 'AssertionError' in result.stderr, result.stderr
    assert oracle in result.stderr, result.stderr


def test_space_ontology_reads_stay_in_their_content_context():
    # #1874/#1927: the LONG inspector is retired. #2121: Space Settings no longer
    # reads either ontology; the Memory Vault and Documents views keep distinct
    # readers built on the shared scoped factory, which sends and validates its
    # scope (tests/js/space_settings_runtime.mjs, mutation-proven in
    # tests/test_space_settings_runtime.py). The parser above stays shared.
    view = (ROOT / 'src/live_mem/static/js/admin/views-space-detail.js').read_text()
    for retired in ('function loadOntologyDefinition(', 'function validateOntology(', "'sd-ontology-scope'", "'ontology_get'"):
        assert retired not in view
    settings = (ROOT / 'frontend/portal/src/shell/space-base/settings-data.js').read_text()
    assert 'settingsOntology' not in settings and 'settingsArchiveOntology' not in settings
    long_module = (ROOT / 'frontend/portal/src/shell/space-base/long/index.jsx').read_text()
    assert "longVaultOntology: { ...ontologyReader('mid_archive'), tab: 'memory', when: route => route.tier === 'long' }" in long_module
    assert "longDocumentOntology: { ...ontologyReader('document'), tab: 'documents' }" in long_module
    assert "ctx.call('ontology_get', { scope })" in settings
    assert "if (r.scope !== undefined && r.scope !== scope || typeof r.content !== 'string') return { status: 'unauthorized' };" in settings
