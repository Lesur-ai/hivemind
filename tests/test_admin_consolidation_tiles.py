"""#779 per-note consolidation tiles derive only from the job's own payload."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "tests/js/admin_consolidation_tiles_runtime.mjs"
CONSOLIDATION = ROOT / "src/live_mem/static/js/admin/views-consolidation.js"
DASHBOARD = ROOT / "src/live_mem/static/js/admin/views-dashboard.js"
CSS = ROOT / "src/live_mem/static/css/admin.css"


def _node() -> str:
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("Node.js runtime unavailable")
    return node


def _run(consolidation: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_node(), str(RUNTIME), str(consolidation)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def _mutant(tmp_path: Path, old: str, new: str) -> Path:
    text = CONSOLIDATION.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    mutant = tmp_path / CONSOLIDATION.name
    mutant.write_text(text.replace(old, new), encoding="utf-8")
    return mutant


def test_consolidation_tiles_runtime() -> None:
    completed = _run(CONSOLIDATION)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "admin consolidation tiles runtime: ok" in completed.stdout


def test_react_document_draws_tiles_from_view_models() -> None:
    source = CONSOLIDATION.read_text(encoding="utf-8")
    assert "HivemindLegacyHost.consolidationView.external()" in source
    assert "tilesView, jobView" in source
    assert "viewHost(" not in source


def test_both_views_share_the_tile_component() -> None:
    dashboard = DASHBOARD.read_text(encoding="utf-8")
    assert "const tiles = PortalJobView.progressTiles(job);" in dashboard
    assert "PortalJobView.progressBar(" not in dashboard


def test_tile_geometry_matches_the_design_contract() -> None:
    css = CSS.read_text(encoding="utf-8")
    assert ".consol-tile-grid { display: flex; flex-wrap: wrap; gap: 4px;" in css
    assert "width: 14px; height: 14px; border-radius: 3px;" in css
    assert ".consol-tile-active { animation: none; }" in css


@pytest.mark.parametrize(
    ("old", "new", "failure"),
    [
        (
            "            if (pin && (pin.total !== total || pin.size !== size)) return unavailable('selection_changed');\n",
            "",
            "a grown selection reflows an existing job's tiles",
        ),
        (
            "            if (notesDone !== Math.min(lotsDone * size, total)) return unavailable('inconsistent');\n",
            "",
            "processed notes not aligned with completed lots are drawn",
        ),
        (
            "                if (int(p.current_batch) !== lotsDone + 1) return unavailable('inconsistent');\n",
            "",
            "an out-of-order active lot is drawn",
        ),
        (
            "lot <= lotsDone ? (i <= confirmed ? 'done' : 'unconfirmed')",
            "lot <= lotsDone ? 'done'",
            "an unacknowledged prefix is shown as consolidated",
        ),
        (
            "            if (errorLot === null || errorLot <= lotsDone || errorLot > lots) return unavailable('inconsistent');\n",
            "",
            "a contradictory failing lot is painted",
        ),
        (
            "job.status === 'queued' || p.phase === 'queued' ? 'selection_pending' : 'missing'",
            "'missing'",
            "a queued job hides that notes are selected at start",
        ),
        (
            "${row.active ? progressTiles(job) : ''}",
            "${row.active ? progressBar(job.progress) : ''}",
            "the job list keeps the old bar",
        ),
        (
            "        if (kept > 0) parts.push(`${kept} kept in SHORT`);\n",
            "",
            "a failure hides that its sources were kept",
        ),
        (
            "if (resultNotes === null || resultLots === null) { confirmed = 0;",
            "if (resultNotes === null || resultLots === null) {",
            "R1-F1: cancellation or crash progress is shown as consolidated",
        ),
        (
            "            else if (resultNotes !== notesDone || resultLots !== lotsDone) return unavailable('inconsistent');\n",
            "",
            "R1-F1: terminal counters contradicting progress are drawn",
        ),
        (
            "reason: 'too_many', total, notesDone: confirmed, terminal };",
            "reason: 'too_many', total, notesDone, terminal };",
            "R1-F1 (round 2): large terminal jobs report unconfirmed progress",
        ),
        (
            "${model.reason === 'too_many' ? sourcesLine(job, model) : ''}",
            "",
            "R1-F1 (round 2): large terminal jobs hide cleanup uncertainty",
        ),
        (
            "{ confirmed = 0; unconfirmedStop = lotsDone > 0; }",
            "{ confirmed = 0; }",
            "R1-F1 (round 2 sweep): a stopped job claims completed batches",
        ),
        (
            "        const terminal = ['succeeded', 'failed'].includes(job.status);",
            "        const terminal = false;",
            "terminal grids keep the running legend and hide cleanup",
        ),
        (
            "            sources: sourcesText(job, model) };",
            "            sources: '' };",
            "#1198: the React tiles hide the source cleanup line",
        ),
        (
            "tiles: job.kind === 'manual_compaction' && !active ? null : tilesView(job),",
            "tiles: tilesView(job),",
            "#1198: a finished manual compaction draws tiles",
        ),
        (
            "                files: (Array.isArray(auto.files) ? auto.files : []).filter(f => f && typeof f.filename === 'string' && f.over_limit === true)",
            "                files: (Array.isArray(auto.files) ? auto.files : []).filter(f => f && typeof f.filename === 'string')",
            "#1198: the React inspector lists files that are not over the limit",
        ),
        (
            "        if (job && job.kind === 'manual_compaction') {\n            return job.progress ?",
            "        if (job && job.kind === 'manual_compaction') {\n            return true ?",
            "#1198: a manual compaction without progress draws an empty bar",
        ),
    ],
)
def test_tile_guards_are_mutation_proven(tmp_path: Path, old: str, new: str, failure: str) -> None:
    completed = _run(_mutant(tmp_path, old, new))
    assert completed.returncode != 0, failure
