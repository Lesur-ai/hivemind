"""Statistical Dashboard charts and panels (#698): structure, safety, mutation-proven.

``tests/js/dashboard_panels_runtime.mjs`` renders every panel from real answers
of the delivered read surface and asserts accessibility structure, escaping,
"missing is not zero", restricted sections and per-panel states. Each guard
below is removed from a copy of a source file and must be caught.
"""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / 'src/live_mem/static/js/admin'
CHARTS = JS / 'dashboard-charts.js'
PANELS = JS / 'dashboard-panels.js'
RUNTIME = ROOT / 'tests/js/dashboard_panels_runtime.mjs'


def _run(charts=CHARTS, panels=PANELS):
    return subprocess.run([shutil.which('node'), str(RUNTIME), str(charts), str(panels)], cwd=ROOT, capture_output=True, text=True)


def test_dashboard_panels_runtime():
    result = _run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'dashboard panels runtime: ok' in result.stdout


def test_new_dashboard_modules_load_nothing_remote_and_use_no_forbidden_sink():
    """No CDN, remote font, script URL, inline script or document sink in the new files (CSP and #698 contract)."""
    for path in (JS / 'dashboard-model.js', CHARTS, PANELS, JS / 'views-dashboard.js'):
        text = path.read_text()
        assert not re.search(r"https?://", text), f'{path.name} references a remote origin'
        for forbidden in ('document.write(', 'insertAdjacentHTML(', 'javascript:', 'eval(', 'new Function(', 'localStorage', 'sessionStorage', 'indexedDB'):
            assert forbidden not in text, f'{path.name} uses {forbidden}'
    css = (ROOT / 'src/live_mem/static/css/admin.css').read_text()
    dash = css[css.index('/* #698: the interactive statistical Dashboard.'):css.index('/* #782: available definitions')]
    assert 'url(' not in dash and '@import' not in dash, 'no remote or extra asset in the Dashboard styles'
    html = (ROOT / 'src/live_mem/static/admin-react.html').read_text()
    order = [html.index(f'/static/js/admin/{name}.js') for name in ('dashboard-model', 'dashboard-charts', 'dashboard-panels', 'views-dashboard')]
    assert order == sorted(order), 'the pure modules load before the view'


CHART_MUTANTS = [
    ("if (value <= 2) return 2;", "if (value <= 2) return 1;"),
    ("return top >= 2 && Number.isInteger(mid) ? [top, mid, 0] : [top, 0];", "return top >= 2 ? [top, mid, 0] : [top, 0];"),
    ("if (!Array.isArray(values) || values.length < 2 || !values.every(Number.isFinite)) return '';", "if (!Array.isArray(values) || values.length < 1) return '';"),
    ("const visible = series.filter(item => item.visible && item.values);", "const visible = series.filter(item => item.values);"),
    ("const ops = series.filter(item => item.family !== 'short');", "const ops = series;"),
    ("const rove = selected !== null && selected < buckets.length ? selected : buckets.length - 1;", "const rove = 0;"),
    ("item.values ? e(m.fmtCount(item.values[i])) : e(m.DASH)", "e(m.fmtCount(item.values ? item.values[i] : 0))"),
    ("const parts = series.filter(item => item.visible).map(item => `${item.label} ${item.values ? m.fmtCount(item.values[index]) : 'not collected'}`);", "const parts = series.map(item => `${item.label} ${item.values ? m.fmtCount(item.values[index]) : '0'}`);"),
    ("<span class=\"dash-bar-name\">${e(row.name)}</span>", "<span class=\"dash-bar-name\">${row.name}</span>"),
    ("const width = Math.max(row.value > 0 ? 2 : 0, Math.round((row.value / top) * 100));", "const width = Math.round((row.value / top) * 100);"),
    ("return action && row.key\n", "return action\n"),
    ("const rove = Math.max(0, view.counts.findIndex(count => count > 0));", "const rove = 0;"),
    ("            return count\n                ? `<button type=\"button\" class=\"dash-bin\"", "            return true\n                ? `<button type=\"button\" class=\"dash-bin\""),
    ("const rove = first ? 0 : -1;", "const rove = -1;"),
    ("${count ? e(m.fmtCount(count)) : ''}</button></td>", "${e(m.fmtCount(count))}</button></td>"),
    ("const isSelected = selected && selected.space === row.space && selected.index === i;", "const isSelected = selected && selected.index === i;"),
    ("<p class=\"dash-readout body-small\" data-readout-target data-rest=\"${e(rest)}\"", "<p class=\"dash-readout body-small\" data-readout-target"),
    ("const every = buckets.length > 24 ? 5 : buckets.length > 12 ? 4 : 1;", "const every = 1;"),
]

PANEL_MUTANTS = [
    ("${(options.disabled || (options.pristine ?? m.isDefaultFilters(filters))) ? ' disabled' : ''}>Reset", ">Reset"),
    ("(options.pristine ?? m.isDefaultFilters(filters))", "m.isDefaultFilters(filters)"),
    ("options.disabled || (options.pristine", "(options.pristine"),
    ("data-filter=\"origin\" data-focus-key=\"filter:origin\"${off}>", "data-filter=\"origin\" data-focus-key=\"filter:origin\">"),
    ("(options.pristine ?? m.isDefaultFilters(filters))", "(options.pristine || m.isDefaultFilters(filters))"),
    ("aria-label=\"${e(options.label || 'Dashboard filters')}\"", "aria-label=\"Dashboard filters\""),
    ("aria-label=\"${e(options.label || 'Dashboard filters')}\"", "aria-label=\"${options.label || 'Dashboard filters'}\""),
    ("function filterBar(filters, spaces, options = {}) {", "function filterBar(filters, spaces, options) {"),
    ("filters.space && !known.has(filters.space) ? option(filters.space, `${filters.space} (not available)`, true) : ''", "''"),
    ("const stale = meta.stale ?", "const stale = false ?"),
    ("if (!view.notes.length) return '';", ""),
    ("const reason = tile.reason ? `<p class=\"dash-kpi-detail body-small text-muted\">${e(tile.reason)}</p>` : '';", "const reason = '';"),
    ("} else if (prev && prev.note) compare", "} else if (false) compare"),
    ("const spark = tile.series ? C().sparkline(tile.series, tile.label) : '';", "const spark = C().sparkline(tile.series || [0, 0], tile.label);"),
    ("...['no_action', 'skipped', 'unknown'].filter(seen)", "...['no_action', 'skipped', 'unknown']"),
    ("const button = (family, state, count, label) => count > 0", "const button = (family, state, count, label) => true"),
    ("return a && m.ACTIVE.every(key => Number.isSafeInteger(a[key])) ? m.ACTIVE.reduce((sum, key) => sum + a[key], 0) : null;", "return a ? m.ACTIVE.reduce((sum, key) => sum + a[key], 0) : null;"),
    ("if (data.others && data.others.spaces > 0)", "if (data.others)"),
    ("(view.execution.n ? C().histogram(family, view) : '')", "C().histogram(family, view)"),
    ("if (!q.n) return `<div><dt>${e(label)}</dt><dd>${e(m.DASH)}</dd></div>`;", ""),
    ("const gainBlock = Number.isSafeInteger(gain.n) && gain.n > 0", "const gainBlock = true"),
    ("${gain.ratio === null || gain.ratio === undefined ? '' :", "${false ? '' :"),
    ("const n = measure && Number.isSafeInteger(measure.reported) ? measure.reported : 0;", "const n = 0;"),
    ("if (Array.isArray(data.destinations) && data.destinations.length) {", "if (data.destinations !== undefined) {"),
    ("if (data.collected === false) return `<div class=\"dash-long\"><h3>${e(title)}</h3>${line(NF)}</div>`;", ""),
    ("const omitted = view.omitted ?", "const omitted = false ?"),
    ("const link = filters.space\n            ?", "const link = true\n            ?"),
    ("return Number.isFinite(value) && value !== 0 ?", "return Number.isFinite(value) ?"),
    ("const open = ui.open && ui.open.includes('service') ? ' open' : '';", "const open = '';"),
    ("if (data === undefined) return '';\n        const open", "const open"),
    ("data-focus-key=\"pager:newer\"${page.index > 0 ? '' : ' disabled'}>", "data-focus-key=\"pager:newer\">"),
    ("${page.hasNext ? '' : ' disabled'}>Older", ">Older"),
    ("`<tr class=\"dash-op-row${row.active ? ' dash-op-row--active' : ''}${row.state === 'failed' ? ' dash-op-row--failed' : ''}\"", "`<tr class=\"dash-op-row\""),
    ("if (row.family === 'consolidation' && !(identity && identity.readOnly))", "if (row.family === 'consolidation')"),
    ("if (row.space) {\n            const base", "if (true) {\n            const base"),
    ("if (page.state === 'skipped') body = line('SHORT admissions are not operations: choose another family to list operations.');", "if (false) body = '';"),
    ("const stale = page.stale ?", "const stale = false ?"),
    ("else if (!page.rows.length) body = line('No operation matches these filters.');", "else if (false) body = '';"),
]


def _mutate(path, old, new, tmp_path):
    source = path.read_text()
    assert source.count(old) == 1, old
    mutant = tmp_path / path.name
    mutant.write_text(source.replace(old, new))
    return mutant


@pytest.mark.parametrize("old,new", CHART_MUTANTS)
def test_dashboard_chart_guards_are_mutation_proven(tmp_path, old, new):
    result = _run(charts=_mutate(CHARTS, old, new, tmp_path))
    assert result.returncode != 0, 'Chart mutation survived: ' + old
    assert 'AssertionError' in result.stderr, result.stdout + result.stderr


@pytest.mark.parametrize("old,new", PANEL_MUTANTS)
def test_dashboard_panel_guards_are_mutation_proven(tmp_path, old, new):
    result = _run(panels=_mutate(PANELS, old, new, tmp_path))
    assert result.returncode != 0, 'Panel mutation survived: ' + old
    assert 'AssertionError' in result.stderr, result.stdout + result.stderr
