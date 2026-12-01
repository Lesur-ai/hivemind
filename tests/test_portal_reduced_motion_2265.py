"""#2265: the legacy reduced-motion rule must not remove the design system's own reduced-motion behaviour.

`src/live_mem/static/css/admin.css` is loaded by the React Portal entry (and by two server-rendered pages) and
carries a blanket `transition: none !important; animation: none !important` for `prefers-reduced-motion`. An
`!important` rule on every element beats the design system's reduced-motion declarations (the Drawer's 300 ms
opacity fade, the Toast fade, the slowed Spinner), so the Portal lost behaviour the design system keeps.

The design system marks every element that declares a reduced-motion alternative with an `hm:motion-reduce:`
utility class; the legacy rule leaves exactly those elements out. These tests pin the links of that chain:
the legacy rule keeps its exemption, the vendored design system still emits the marker, and the built Portal
stylesheet still carries the fade. The browser-level proof is tests/e2e/admin_reduced_motion_2265.spec.mjs.
"""

import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMIN_CSS = ROOT / "src/live_mem/static/css/admin.css"
SHELL_CSS = ROOT / "src/live_mem/static/portal/shell.css"
DS_ARCHIVE = ROOT / "third_party/hivemind-ui/hivemind-ui.tgz"
LEGACY_JS = ROOT / "src/live_mem/static/js"

MARKER = "hm:motion-reduce:"
EXEMPTION = f':not([class*="{MARKER}"])'


def _blocks(css, prefix):
    """Bodies of every `prefix { ... }` block, matching nested braces (comments stripped by the caller)."""
    bodies = []
    for match in re.finditer(re.escape(prefix) + r"\s*\{", css):
        depth, index = 1, match.end()
        while depth and index < len(css):
            depth += {"{": 1, "}": -1}.get(css[index], 0)
            index += 1
        bodies.append(css[match.end() : index - 1])
    return bodies


def _kill_rules(body):
    """(selector list, declarations) of rules that force `transition: none` or `animation: none` with !important."""
    rules = []
    for selectors, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
        if re.search(r"(transition|animation)\s*:\s*none\s*!important", declarations):
            rules.append((selectors.strip(), declarations))
    return rules


def _is_broad(selector):
    """True when a selector has no class, id or attribute of its own, so it would match design-system elements."""
    without_exemption = selector.replace(EXEMPTION, "")
    return not re.search(r"[.#\[]", without_exemption)


def _broad_selectors():
    css = re.sub(r"/\*.*?\*/", "", ADMIN_CSS.read_text(), flags=re.S)
    found = []
    for body in _blocks(css, "@media (prefers-reduced-motion: reduce)"):
        for selectors, _ in _kill_rules(body):
            found.extend(s.strip() for s in selectors.split(",") if _is_broad(s))
    return found


def test_legacy_blanket_rule_exists_and_exempts_design_system_elements():
    broad = _broad_selectors()
    # The legacy surfaces still rely on the blanket rule: it must exist...
    assert broad, "the legacy reduced-motion blanket rule disappeared; legacy screens would animate again"
    # ...and every one of its selectors, pseudo-elements included, must leave design-system elements alone.
    unprotected = [selector for selector in broad if EXEMPTION not in selector]
    assert not unprotected, (
        "a broad reduced-motion `!important` rule in admin.css applies to design-system components again "
        f"and removes their reduced-motion fade (#2265): {unprotected}"
    )


def test_exemption_covers_the_element_and_both_pseudo_elements():
    assert set(_broad_selectors()) == {EXEMPTION, f"{EXEMPTION}::before", f"{EXEMPTION}::after"}


def test_vendored_design_system_still_marks_its_reduced_motion_fade():
    with tarfile.open(DS_ARCHIVE) as archive:
        index_js = archive.extractfile("package/dist/index.js").read().decode()
    # The Drawer popup declares its reduced-motion alternative (opacity fade) with the marker the exemption keys on.
    drawer_classes = re.findall(r'"[^"]*hm:duration-300[^"]*"', index_js)
    assert any(f"{MARKER}transition-opacity" in classes for classes in drawer_classes), (
        "the design system no longer marks the Drawer's reduced-motion fade with `hm:motion-reduce:`; "
        "the admin.css exemption would stop protecting it"
    )


def test_built_portal_stylesheet_carries_the_fade_the_legacy_rule_must_not_remove():
    shell_css = SHELL_CSS.read_text()
    # The rule sits inside a `prefers-reduced-motion:reduce` media block, next to the other reduce utilities.
    assert re.search(
        r"@media \(prefers-reduced-motion:reduce\)\{(?:[^{}]*\{[^{}]*\})*?"
        r"\.hm\\:motion-reduce\\:transition-opacity\{transition-property:opacity",
        shell_css,
    ), "shell.css lost the design system's reduced-motion opacity transition"


def test_legacy_markup_never_carries_the_design_system_marker():
    # An element carrying the marker escapes the legacy rule; legacy renderers must therefore never emit it.
    offenders = [str(path.relative_to(ROOT)) for path in LEGACY_JS.rglob("*.js") if MARKER in path.read_text()]
    assert not offenders, f"legacy scripts use the design-system reduced-motion marker: {offenders}"
