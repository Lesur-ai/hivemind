"""Portal consolidation consumes the real shared refresh controller."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "tests/js/admin_consolidation_live_refresh_runtime.mjs"
CONSOLIDATION = ROOT / "src/live_mem/static/js/admin/views-consolidation.js"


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


def test_consolidation_view_live_refresh_is_bounded() -> None:
    completed = _run(CONSOLIDATION)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "admin consolidation live refresh runtime: ok" in completed.stdout


@pytest.mark.parametrize(("old", "new", "failure"), [
    (
        "await loadLanes(epoch, automatic ? laneIds(state.data) : undefined, isCurrent);",
        "await loadLanes(epoch, undefined, isCurrent);",
        "automatic inventory scan",
    ),
    (
        "        if (!current()) return;\n        if (!data",
        "        if (!data",
        "late response paints another session",
    ),
    (
        "            if (id && seen.has(key)) return;\n",
        "",
        "duplicate jobs",
    ),
    (
        "        history.sort((a, b) => Date.parse(b.finished_at) - Date.parse(a.finished_at));",
        "        history.sort((a, b) => Date.parse(a.finished_at) - Date.parse(b.finished_at));",
        "oldest-first history",
    ),
    (
        "        const captured = scopedItems(scan.spaces).map(s => String(s.space_id || '')).filter(Boolean);",
        "        const captured = scan.spaces.map(s => String(s.space_id || '')).filter(Boolean);",
        "scope expansion in stale bulk confirmation",
    ),
    (
        "if (!['running', 'queued', 'succeeded', 'failed', 'not_found'].includes(data && data.status)) {",
        "if (false) {",
        "error overwrites the detail snapshot",
    ),
    (
        "        if (!initialLane) void PortalRefresh.refresh().catch(() => {});",
        "        void PortalRefresh.refresh().catch(() => {});",
        "redundant initial read in embedded view",
    ),
    (
        "        return !!(m && m.style && m.style.display === 'flex');",
        "        return !!m;",
        "closed modal keeps following its job",
    ),
    (
        "        const labels = new Set(visible.map(job => guaranteeView(job.guarantee).label));",
        "        const labels = new Set(visible.map(() => guaranteeView('in_memory_best_effort').label));",
        "embedded history uses in-memory wording for a durable lane",
    ),
    (
        "            document.getElementById(state.data ? 'consolFreshness' : 'consolLanes').innerHTML = unavailable;",
        "            void unavailable;",
        "unavailable session silently stays loading",
    ),
])
def test_consumer_guards_mutation_proven(tmp_path, old, new, failure):
    result = _run(_mutant(tmp_path, old, new))
    assert result.returncode != 0, failure


@pytest.mark.parametrize(
    ("old", "new", "finding"),
    [
        (
            "        const retainedDenials = Array.isArray(liveIds) && state.data\n"
            "            ? scopedItems(state.data.denied_spaces).filter(item => !liveIds.includes(item.space_id)) : [];",
            "        const retainedDenials = [];",
            "F4: unrequested denied spaces disappear during a live tick",
        ),
        (
            "        if (!lanes.length) return { state: denied.length ? 'denied' : 'empty', denied };\n",
            "",
            "F5: missing lane visibility is presented as quiet activity",
        ),
        (
            '                <button type="button" class="btn btn-secondary btn-sm" data-action="consol-stale-toggle" aria-expanded="true">Hide notes</button>',
            "",
            "F6: expanded notes panel has no collapse control",
        ),
        (
            "        else _staleGen += 1; // A late scan must not repaint or refill the collapsed panel.\n",
            "",
            "F6: a late scan repopulates the collapsed panel",
        ),
    ],
)
def test_round_one_consolidation_fixes_are_mutation_proven(tmp_path: Path, old: str, new: str, finding: str) -> None:
    completed = _run(_mutant(tmp_path, old, new))
    assert completed.returncode != 0, f"the runtime must reject {finding}"


@pytest.mark.parametrize(
    ("old", "new", "failure"),
    [
        (
            "        if (inspector.published) return inspector.open && owned() && state.page.mount.isConnected;",
            "        if (inspector.published) return owned() && state.page.mount.isConnected;",
            "#1198: a closed drawer adopts a late job read",
        ),
        (
            "bulk.phase !== 'confirm' || bulk.submitting) return;",
            "bulk.phase !== 'confirm') return;",
            "#1198: a second confirmation submits the stale set twice",
        ),
        (
            "        if (!state.bulk || state.bulk.keepFor !== state.renderSeq || !owned()) state.bulk = null;",
            "        if (!owned()) state.bulk = null;",
            "#1198: a later visit resurrects the all-stale summary",
        ),
        (
            "            lanes: state.data ? (({ jobs, ...view }) => view)(lanesView(state.data)) : null,",
            "            lanes: state.data ? lanesView(state.data) : null,",
            "#1198: raw job payloads cross the presentation boundary",
        ),
        (
            "                if (!live() || !Object.hasOwn(page.draft, name)) return;",
            "                if (!live()) return;",
            "#1198: an unknown field enters the threshold draft",
        ),
        (
            "        let minNotes = parseInt(owned() ? state.page.draft.minNotes : notesEl && notesEl.value, 10);",
            "        let minNotes = parseInt(notesEl && notesEl.value, 10);",
            "#1198: the published scan ignores the draft thresholds",
        ),
        (
            "        const sub = owned() ? null : document.getElementById('consolSubtitle');",
            "        const sub = document.getElementById('consolSubtitle');",
            "#1198: a lane read writes into the React-owned subtitle",
        ),
    ],
)
def test_react_screen_guards_mutation_proven(tmp_path: Path, old: str, new: str, failure: str) -> None:
    completed = _run(_mutant(tmp_path, old, new))
    assert completed.returncode != 0, failure
