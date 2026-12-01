"""Legacy compatibility host contract (#1195).

Runtime proof of bootstrap ownership, idempotent registrations, scoped modal
generations, route/fragment mounts and abortable transport, plus the recorded
free-global inventory and the route qualification matrix.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/live_mem/static"
API_PATH = STATIC / "js/admin-api.js"
HOST_PATH = STATIC / "js/admin/legacy-host.js"
REFRESH_PATH = STATIC / "js/admin/portal-refresh.js"
APP_PATH = STATIC / "js/admin-app.js"
CAPABILITIES_PATH = STATIC / "js/admin-tool-capabilities.generated.js"
RUNTIME_PATH = ROOT / "tests/js/admin_legacy_host_runtime.mjs"
CONTRACT_PATH = ROOT / "tests/fixtures/admin_legacy_host_v1.json"

NAMED_CONTRACTS = (
    "esc", "icon", "pageHeader", "panel", "dataTable", "pill", "copyable",
    "showModal", "showDestructiveModal", "showToast", "registerAction",
    "AdminRouter", "callTool", "cache",
)
# Minified vendor bundles are not scanned; their single global is declared.
VENDOR_GLOBALS = {
    "vendor/marked.min.js": "marked",
    "vendor/purify.min.js": "DOMPurify",
    "vendor/js-yaml.min.js": "jsyaml",
}


def _run(api=API_PATH, host=HOST_PATH, refresh=REFRESH_PATH, app=APP_PATH):
    node = shutil.which("node")
    assert node is not None, "Node.js is required for the legacy host runtime harness"
    return subprocess.run(
        [node, str(RUNTIME_PATH), str(api), str(host), str(refresh), str(app), str(CAPABILITIES_PATH)],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


def test_legacy_host_runtime_contract():
    completed = _run()
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip() == "admin legacy host runtime: ok"


@pytest.mark.parametrize("target,guard,replacement", [
    # #1200 R1-F1: a pending generic confirm keeps keyboard focus in its modal.
    ("host", "            m.querySelector('.modal-card')?.focus({ preventScroll: true });\n", ""),
    ("host", "if (ok && generation === _modalGeneration) closeModal();", "if (ok) closeModal();"),
    ("host", "    _modalGeneration += 1;\n    const m = document.getElementById('adminModal');\n    if (m) m.style.display = 'none';",
     "    const m = document.getElementById('adminModal');\n    if (m) m.style.display = 'none';"),
    ("host", "        if (bootstrapOwner !== null) return false;\n", ""),
    ("host", "        if (pinned !== null && pinned !== BOOTSTRAP_OWNERS[owner]) return false;\n", ""),
    ("host", "    if (Object.prototype.hasOwnProperty.call(_actionHandlers, name)) return _actionHandlers[name] === handler;\n", ""),
    ("host", "            if (Object.prototype.hasOwnProperty.call(registry, name)) return registry[name] === renderFn;\n", ""),
    ("host", "                    entry.target.removeEventListener(entry.type, entry.listener, entry.options);\n", ""),
    ("host", "                for (const id of timers) clearTimeout(id);\n", ""),
    ("host", "                if (controller) controller.abort();\n", ""),
    ("host", "            if (!fragment.isCurrent()) fragment.dispose({ clear: false });\n            else return null;\n",
     "            if (!fragment.isCurrent()) fragment.dispose({ clear: false });\n"),
    ("host", "        if (routeMount && routeMount.isCurrent()) return null;\n", ""),
    ("host", "        if (!sessionGenerationIsCurrent(sessionGeneration) || epoch !== AdminRouter.epoch) return null;\n", ""),
    ("host", "    function endSession() {\n        if (routeMount) routeMount.dispose({ clear: false, endRoute: false, releaseDialog: false });",
     "    function endSession() {\n        if (false) routeMount.dispose({ clear: false, endRoute: false, releaseDialog: false });"),
    ("api", "        if (e && e.name === 'AbortError') throw e;\n", ""),
    # PR #1241 R1-F1: a disposed mount keeps no executable dialog confirm.
    ("host", "            if (generation !== _modalGeneration || m.style.display !== 'flex') return;\n", ""),
    ("host", "                if (releaseDialog) _releaseDialogOpenedSince(dialogSince);\n", ""),
    ("host", "    if (!m || m.style.display !== 'flex' || _modalFlowStart <= since) return;",
     "    if (!m || m.style.display !== 'flex') return;"),
    # PR #1241 R1-F1 (R2) / R1-F2: disposing a fragment ends its epoch, so its
    # pending continuations and its refresh registration become stale.
    ("host", "                if (endRoute && AdminRouter.epoch === epoch) {", "                if (endRoute && kind === 'route' && AdminRouter.epoch === epoch) {"),
    ("app", "    if (!_legacyShellSelected) return;\n", ""),
    # #1197: only the React bootstrap may own the Space frame, once.
    ("host", "            if (bootstrapOwner !== 'react-shell' || spaceFrameOwner !== null) return false;\n", ""),
    # #1202: only the React bootstrap may own the LONG presentations, once.
    ("host", "            if (bootstrapOwner !== 'react-shell' || longViewOwner !== null) return false;\n", ""),
    ("host", "            if (bootstrapOwner !== 'react-shell' || jobsViewOwner !== null) return false;\n", ""),
    ("host", "jobsViewOwner.update(Object.freeze({ ...state }))", "jobsViewOwner.update(state)"),
    ("host", "            if (spaceFrameOwner && state && typeof state === 'object') spaceFrameOwner.update(Object.freeze({ ...state }));",
     "            if (spaceFrameOwner && state && typeof state === 'object') spaceFrameOwner.update(state);"),
    # #1199: extend the existing ownership scenario to the complete Dashboard.
    ("host", "            if (bootstrapOwner !== 'react-shell' || dashboardViewOwner !== null) return false;\n", ""),
    ("host", "dashboardViewOwner.update(Object.freeze({ ...view }))", "dashboardViewOwner.update(view)"),
    # #1198: only the React bootstrap may own the Consolidation view, once.
    ("host", "            if (bootstrapOwner !== 'react-shell' || consolidationViewOwner !== null) return false;\n", ""),
    ("host", "consolidationViewOwner.update(Object.freeze({ ...view }))", "consolidationViewOwner.update(view)"),
    ("host", "        : HivemindLegacyHost.consolidationView.launcher();", "        : null;"),
    ("host", "consolidationViewOwner.toast(kind, text) === true", "true"),
    # #1203: only the React bootstrap may own the documents catalogue, once.
    ("host", "            if (bootstrapOwner !== 'react-shell' || documentsViewOwner !== null) return false;\n", ""),
    ("host", "            if (!owner || typeof owner !== 'object' || typeof owner.update !== 'function' || typeof owner.filters !== 'function') return false;\n", ""),
    ("host", "documentsViewOwner.update(Object.freeze({ ...state }))", "documentsViewOwner.update(state)"),
    # #1205: only the React bootstrap may own the Graph explorer, once, with
    # both ports; it receives a frozen copy and withdraws only a named mount.
    ("host", "            if (bootstrapOwner !== 'react-shell' || graphViewOwner !== null) return false;\n", ""),
    ("host", " || typeof owner.update !== 'function' || typeof owner.withdraw !== 'function') return false;", " || typeof owner.update !== 'function') return false;"),
    ("host", "graphViewOwner.update(Object.freeze({ ...view }))", "graphViewOwner.update(view)"),
    ("host", "            if (graphViewOwner && mount) graphViewOwner.withdraw(mount);", "            if (graphViewOwner) graphViewOwner.withdraw(mount);"),
])
def test_legacy_host_guards_are_mutation_proven(tmp_path, target, guard, replacement):
    paths = {"host": HOST_PATH, "api": API_PATH, "app": APP_PATH, "refresh": REFRESH_PATH}
    source = paths[target].read_text(encoding="utf-8")
    assert source.count(guard) == 1, guard
    mutant = tmp_path / paths[target].name
    mutant.write_text(source.replace(guard, replacement, 1), encoding="utf-8")
    completed = _run(**{target: mutant})
    assert completed.returncode != 0, f"runtime did not detect the mutation of {guard!r}"
    assert "AssertionError" in completed.stderr, completed.stdout + completed.stderr


def test_portal_html_loads_one_host_between_transport_and_views():
    html = (STATIC / "admin-react.html").read_text(encoding="utf-8")
    scripts = re.findall(r'<script src="/static/([^"]+)"></script>', html)
    assert scripts.count("js/admin/legacy-host.js") == 1
    order = [scripts.index(name) for name in (
        "js/admin-tool-capabilities.generated.js", "js/admin-api.js", "js/admin/legacy-host.js",
        "js/admin/portal-refresh.js",
    )]
    assert order == sorted(order)
    assert all(scripts.index("js/admin/portal-refresh.js") < index for index, name in enumerate(scripts)
               if name.startswith("js/admin/views-"))
    assert 'id="adminModal"' not in html, "the host creates the single dialog node itself"


# ── Free-global inventory ────────────────────────────────────────────────

_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_KEYWORDS = {"return", "typeof", "case", "do", "else", "in", "of", "delete", "void", "throw", "new"}


def _code_identifiers(source: str) -> set[str]:
    """Identifiers in code (not strings, comments or regex bodies) that are not
    property accesses or object-literal keys. Template-literal interpolations
    are code."""
    found: set[str] = set()
    i, n = 0, len(source)
    last = ""  # last significant code token, for regex detection
    braces: list[str] = []  # 'code' or 'template' frames for ${ ... }

    def template(start: int) -> int:
        j = start
        while j < n:
            ch = source[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "`":
                return j + 1
            if ch == "$" and j + 1 < n and source[j + 1] == "{":
                braces.append("template")
                return j + 2
            j += 1
        return j

    while i < n:
        ch = source[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if source.startswith("//", i):
            i = source.find("\n", i)
            i = n if i < 0 else i
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch in "'\"":
            j = i + 1
            while j < n and source[j] != ch:
                j += 2 if source[j] == "\\" else 1
            i, last = j + 1, "str"
            continue
        if ch == "`":
            i, last = template(i + 1), "str"
            continue
        if ch == "}" and braces:
            frame = braces.pop()
            if frame == "template":
                i, last = template(i + 1), "str"
                continue
            i, last = i + 1, "}"
            continue
        if ch == "{":
            braces.append("code")
            i, last = i + 1, "{"
            continue
        if ch == "/" and (last == "" or last in _REGEX_PRECEDERS or last in _REGEX_KEYWORDS):
            j, in_class = i + 1, False
            while j < n and source[j] != "\n":
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == "[":
                    in_class = True
                elif source[j] == "]":
                    in_class = False
                elif source[j] == "/" and not in_class:
                    break
                j += 1
            j += 1
            while j < n and source[j].isalpha():
                j += 1
            i, last = j, "regex"
            continue
        match = _IDENT.match(source, i)
        if match:
            name = match.group()
            before = source[:i].rstrip()
            after = source[match.end():].lstrip()
            key = last in ("{", ",") and after.startswith(":") and not after.startswith("::")
            if not key and not (before.endswith(".") and not before.endswith("...")):
                found.add(name)
            i, last = match.end(), name
            continue
        if ch.isdigit():
            j = i
            while j < n and (source[j].isalnum() or source[j] in "._"):
                j += 1
            i, last = j, "num"
            continue
        i, last = i + 1, ch
    return found


_DECLARATION = re.compile(
    r"^(?:(?:async\s+)?function\s+(?P<fn>[A-Za-z_$][\w$]*)\s*\((?P<params>[^)]*)\)"
    r"|(?:const|let|var)\s+(?P<binding>[A-Za-z_$][\w$]*)\s*=\s*(?P<rhs>[^\n]*)"
    r"|class\s+(?P<cls>[A-Za-z_$][\w$]*))",
    re.MULTILINE,
)
_ARROW = re.compile(r"^(?:async\s+)?(?:\((?P<list>[^()]*)\)|(?P<one>[A-Za-z_$][\w$]*))\s*=>")
# A consumer that declares the same name locally (any depth) shadows the global.
_LOCAL = re.compile(r"\b(?:const|let|var|function)\s+([A-Za-z_$][\w$]*)")
_WINDOW = re.compile(r"\bwindow\.([A-Za-z_$][\w$]*)\s*=(?!=)")


def _signature(params: str) -> str:
    return re.sub(r"\s+", " ", params).strip()


def _scripts() -> list[str]:
    html = (STATIC / "admin-react.html").read_text(encoding="utf-8")
    return re.findall(r'<script src="/static/([^"]+)"></script>', html)


def compute_inventory() -> dict[str, dict]:
    declared: dict[str, dict] = {}
    for script in _scripts():
        if script in VENDOR_GLOBALS:
            declared[VENDOR_GLOBALS[script]] = {"owner": script, "kind": "vendor"}
            continue
        source = (STATIC / script).read_text(encoding="utf-8")
        for match in _DECLARATION.finditer(source):
            if match.group("fn"):
                entry = {"owner": script, "kind": "function", "params": _signature(match.group("params"))}
                declared.setdefault(match.group("fn"), entry)
            elif match.group("binding"):
                entry = {"owner": script, "kind": "binding"}
                arrow = _ARROW.match(match.group("rhs"))
                if arrow:
                    entry = {"owner": script, "kind": "function",
                             "params": _signature(arrow.group("list") if arrow.group("list") is not None else arrow.group("one"))}
                declared.setdefault(match.group("binding"), entry)
            else:
                declared.setdefault(match.group("cls"), {"owner": script, "kind": "class"})
        for name in _WINDOW.findall(source):
            declared.setdefault(name, {"owner": script, "kind": "window"})
    consumers: dict[str, set[str]] = {name: set() for name in declared}
    for script in _scripts():
        if script in VENDOR_GLOBALS:
            continue
        source = (STATIC / script).read_text(encoding="utf-8")
        used = _code_identifiers(source)
        local = {name for name in _LOCAL.findall(source) if declared.get(name, {}).get("owner") != script}
        for name in (used - local) & declared.keys():
            if declared[name]["owner"] != script:
                consumers[name].add(script)
    inventory = {}
    for name in sorted(declared):
        if consumers[name]:
            inventory[name] = {**declared[name], "consumers": sorted(consumers[name])}
    return inventory


def _contract() -> dict:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def test_scanner_separates_code_from_strings_comments_and_properties():
    source = (
        "// esc in a comment\n/* pill */ const a = 'panel'; const b = \"icon\";\n"
        "const c = `copyable ${esc(x)} ${`${pill(y)}`}`; const d = obj.showToast; const e = /callTool/g;\n"
        "if (ok) return /cache/.test(z); const f = [...rest]; const g = { icon: 1, panel, h: a ? b : c };\n"
    )
    assert _code_identifiers(source) == {"const", "a", "b", "c", "esc", "x", "pill", "y", "d", "obj",
                                         "e", "if", "ok", "return", "z", "f", "rest", "g", "panel"}


def test_free_global_inventory_matches_the_recorded_contract():
    recorded = _contract()["inventory"]
    computed = compute_inventory()
    assert computed == recorded, (
        "A legacy free global changed owner, signature or consumers. Update "
        "tests/fixtures/admin_legacy_host_v1.json and DESIGN/hivemind/ADMIN_LEGACY_HOST.md "
        "only after reviewing the change."
    )


def test_named_shared_contracts_keep_owner_and_signature():
    inventory = _contract()["inventory"]
    owners = {name: inventory[name]["owner"] for name in NAMED_CONTRACTS}
    assert owners.pop("callTool") == "js/admin-api.js"
    assert set(owners.values()) == {"js/admin/legacy-host.js"}
    expected = {
        "esc": "s", "icon": "name", "pageHeader": "title, actionsHtml = '', accessibleTitle = ''",
        "panel": "bodyHtml", "dataTable": "headers, rowsHtml", "pill": "kind, label",
        "copyable": "value, display", "showModal": "title, bodyHTML, btnLabel, onConfirm",
        "showDestructiveModal": "opts", "showToast": "kind, text", "registerAction": "name, handler",
        "callTool": "toolName, args = {}, { signal } = {}",
    }
    for name, params in expected.items():
        assert inventory[name]["params"] == params, name
    assert inventory["AdminRouter"]["kind"] == inventory["cache"]["kind"] == "binding"
    assert inventory["esc"]["consumers"], "every view consumes the shared escaper"
    # The pinned ADM-01 one-liner is still the escaper the views receive.
    host = HOST_PATH.read_text(encoding="utf-8")
    # #1740: views-access.js was fmtTimestamp's last legacy-script consumer; the React shell
    # still reads it through the host, so its owner and signature stay pinned at the source.
    assert re.search(r"^function fmtTimestamp\(iso, \{ readable = false \} = \{\}\) \{", host, re.MULTILINE)
    assert re.search(r"^const esc = s => \(s\|\|''\)\.replace\(/&/g,'&amp;'\)", host, re.MULTILINE)


# ── Route qualification matrix ───────────────────────────────────────────

def test_route_matrix_covers_every_registered_view_and_existing_test():
    matrix = _contract()["routes"]
    registered = set()
    for path in (STATIC / "js/admin").glob("views-*.js"):
        registered.update(re.findall(r"AdminViews\.register\('([a-z-]+)'", path.read_text(encoding="utf-8")))
    hosted = {row["view"] for row in matrix if row["view"] is not None}
    assert registered <= hosted, f"unqualified views: {sorted(registered - hosted)}"
    for row in matrix:
        assert row["route"] and row["samples"], row
        assert row["executed"], f"{row['route']} has no executed proof"
        for test in row["executed"] + row["browser"]:
            assert (ROOT / test.split("::")[0]).exists(), test


def test_route_matrix_samples_dispatch_to_their_view():
    contract = _contract()
    handoffs = contract["route_handoffs"]
    rows = [row for row in contract["routes"] if row["view"] is not None]
    samples = [[sample, *handoffs.get(sample, [None, row["view"]])] for row in rows for sample in row["samples"]]
    assert handoffs.keys() <= {sample for sample, _, _ in samples}
    program = HOST_PATH.read_text(encoding="utf-8") + "\n" + """
const samples = %s;
const failures = [];
for (const [hash, target, view] of samples) {
    const matched = _matchRoute(hash);
    if (target !== null && matched.normalize !== target) failures.push([hash, target, matched.normalize]);
    let actual = matched.view;
    if (matched.normalize) actual = _matchRoute(matched.normalize).view;
    if (actual === '__normalize-operator') actual = 'operator';
    if (actual !== view) failures.push([hash, view, actual]);
}
if (failures.length) { console.error(JSON.stringify(failures)); process.exit(1); }
console.log(samples.length);
""" % json.dumps(samples)
    node = shutil.which("node")
    assert node is not None
    stub = "globalThis.document = { addEventListener() {}, documentElement: null };\n"
    completed = subprocess.run([node, "-e", stub + program], cwd=ROOT, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert int(completed.stdout.strip()) == len(samples)
