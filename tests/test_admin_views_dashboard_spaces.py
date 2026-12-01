# -*- coding: utf-8 -*-
"""
Per-view source-contract pins for P8-2 (issue #140): Dashboard and Spaces.

Dashboard and Spaces parity, including data availability and refresh races.
Source-inspection style, no browser/heavy imports — matches the convention in
tests/test_admin_console_security.py (§7.2.1 of the contract names this
file explicitly as the P8-2 per-view pin file).

views-dashboard.js and views-spaces.js are real views now, not
honest-placeholder stubs. The shared forbidden-sink / emoji guards in
tests/test_admin_console_security.py still cover them (they iterate
_VIEW_MODULE_FILES, which keeps every module; the stub-only assertions
skip any file that no longer declares itself a "— stub"). This file adds
the P8-2 data-honesty / behavioral / accessibility pins on top of that.
"""

import re
from pathlib import Path

_STATIC_DIR = Path(__file__).parent.parent / "src" / "live_mem" / "static"
_DASHBOARD = _STATIC_DIR / "js" / "admin" / "views-dashboard.js"
_SPACES = _STATIC_DIR / "js" / "admin" / "views-spaces.js"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _function_body(content: str, signature_re: str) -> str:
    """Extract a top-level `function name(...) { ... }` body (brace-balance
    naive: relies on the closing brace being at column 4, matching this
    codebase's 4-space-indented function style, same technique already used
    by tests/test_admin_console_security.py)."""
    match = re.search(signature_re + r"\s*\{(.*?)\n    \}", content, re.DOTALL)
    assert match, f"pattern not found: {signature_re}"
    return match.group(1)


class TestRegistration:
    def test_dashboard_registers(self):
        content = _read(_DASHBOARD)
        assert "AdminViews.register('dashboard'" in content

    def test_spaces_registers(self):
        content = _read(_SPACES)
        assert "AdminViews.register('spaces'" in content


class TestDashboardRequestBudget:
    """§17 Home: inventory then one explicit-ID page; no tokens or health probe.
    The runtime proves 20-space/3-note-space bounds and periodic cost."""

    def test_system_whoami_never_called_directly(self):
        content = _read(_DASHBOARD)
        assert "callTool('system_whoami'" not in content, (
            "Dashboard must read _ctx().identity (shell-cached), never call "
            "system_whoami itself (§4.2 D7 / §5.2)."
        )

    def test_the_only_whoami_reread_is_the_hosts_pre_mutation_confirmation(self):
        # Home no longer launches consolidations (#2138). The host still
        # defines the confirmation helper (§5.2), with no legacy view callers.
        content = _read(_DASHBOARD)
        assert content.count("confirmSessionIdentity") == 0
        assert content.count("_homeScan") == 0
        host = _read(_STATIC_DIR / "js" / "admin" / "legacy-host.js")
        confirmation = _function_body(host, r"async function confirmSessionIdentity\(\)")
        assert confirmation.count("callTool('system_whoami'") == 1
        assert host.count("callTool('system_whoami'") == 1

    def test_home_does_not_read_tokens_and_uses_explicit_queue_scope(self):
        content = _read(_DASHBOARD)
        assert "callTool('admin_list_tokens'" not in content
        assert "callTool('bank_consolidation_queues', { space_ids: chosen.join(',') })" in content
        assert "PortalRefresh.register({ refresh: _refreshHome" in content

    def test_no_polling(self):
        content = _read(_DASHBOARD)
        assert "setInterval(" not in content
        assert "setTimeout(" not in content

    # #2163: the two #699 witnesses of the explicit admin check (its in-flight
    # button and its title) were retired with that check by #804. The shared
    # health read stays single-flight, mutation-proven by
    # test_admin_session_generation.py, and the indicator's accessible name is
    # asserted by tests/e2e/admin_react_shell_1196.spec.mjs.

    def test_health_and_refresh_are_session_guarded(self):
        shell = _read(_STATIC_DIR / "js" / "admin-app.js")
        health = _function_body(shell, r"function refreshHeaderHealth\(\)")
        assert "sessionGenerationIsCurrent(generation)" in health
        content = _read(_DASHBOARD)
        rest_body = _function_body(content, r"async function _pass\(view, gen, \{ inventory, resetPage, isCurrent \}\)")
        assert "_home === view && _current(view.ctx) && view.generation === gen && isCurrent()" in rest_body


class TestDashboardRecentActivity:
    def test_active_work_is_bounded_and_painting_makes_no_call(self):
        content = _read(_DASHBOARD)
        body = _function_body(content, r"function _paintActive\(view\)")
        assert "active.jobs.slice(0, ACTIVE_CARDS_LIMIT)" in body
        assert "const ACTIVE_CARDS_LIMIT = 6;" in content and "const ACTIVE_SPACES_LIMIT = 12;" in content
        assert "callTool(" not in body, (
            "The live strip is painted from the already-fetched queue response: "
            "zero extra call while painting."
        )

    def test_activity_row_links_to_space_detail(self):
        content = _read(_DASHBOARD)
        assert "'#/spaces/' + encodeURIComponent(job.space_id)" in content


class TestSpacesInventory:
    def test_three_columns_prioritize_full_names_and_available_memory(self):
        content = _read(_SPACES)
        assert "dataTable(['Space', 'Memory', 'Consolidation']" in content
        name = _function_body(content, r"function _idCellHtml\(id\)")
        assert "${esc(id)}</a>" in name
        assert "truncateMiddle" not in name
        assert "mono-data spaces-id-link" not in name

    def test_load_table_makes_no_per_row_calls(self):
        content = _read(_SPACES)
        body = _function_body(content, r"async function _loadTable\(epochAtCall\)")
        assert "space_info" not in body
        assert "graph_status" not in body
        assert body.count("callTool(") == 1, (
            "Spaces route-entry load must be exactly one catalog call — no enrichment N+1."
        )

    def test_row_navigation_is_a_plain_anchor(self):
        """§3.3.2 rule 1: pure navigation must be a real anchor, no
        data-action, no AdminRouter.go() indirection."""
        content = _read(_SPACES)
        body = _function_body(content, r"function _idCellHtml\(id\)")
        assert re.search(r"<a href=\"\$\{esc\(href\)\}\"", body)
        assert "AdminRouter.go(" not in body
        assert "data-action=\"spaces-open-detail\"" not in content
        # After a successful mutation the launcher may follow its returned
        # space. Pure row navigation still remains a real anchor.
        rows = _function_body(content, r"function _tableRowsHtml\(rows\)")
        assert "AdminRouter.go(" not in rows
        assert 'class="spaces-activity-link" href=' in rows


class TestDashboardSpaceCreateGate:
    def test_empty_dashboard_cta_requires_manage(self):
        content = _read(_DASHBOARD)
        tiles = _function_body(content, r"function _paintSpaces\(view\)")
        assert "const manage = _hasManage(view.ctx.identity);" in tiles
        assert "actionHtml: manage ?" in tiles


class TestSpacesInventoryRequests:
    """§5.3 amendment: stale diagnostics live only in Consolidation."""

    def test_stale_scan_removed_from_spaces(self):
        content = _read(_SPACES)
        assert "bank_stale_spaces" not in content
        assert "spaces-filter-tab" not in content
        assert 'label for="spacesSearch"' in content

    def test_stale_spaces_not_called_from_initial_load(self):
        content = _read(_SPACES)
        load_body = _function_body(content, r"async function _loadTable\(epochAtCall\)")
        assert "bank_stale_spaces" not in load_body
        render_body = _function_body(content, r"function render\(contentEl, params, ctx\)")
        assert "bank_stale_spaces" not in render_body


class TestSpacesCreateForm:
    def test_creation_uses_canonical_slugs_and_existing_ids_keep_the_legacy_grammar(self):
        content = _read(_SPACES)
        assert "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$" in content
        body = _function_body(content, r"async function _submitCreate\(state, values, writeGrant\)")
        assert "!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(spaceId) || spaceId.length > 64" in body
        assert "SPACE_ID_RE.test(spaceId)" not in body
        assert "SPACE_ID_RE.test(id) && loaded.has(id)" in content

    def test_mono_tenant_help_text_present(self):
        content = (_STATIC_DIR.parent.parent.parent / "frontend/portal/src/shell/SpaceSetup.jsx").read_text(encoding="utf-8")
        assert "Grants apply to this space and do not create a tenant boundary." in content

    def test_create_form_reads_no_owner_datalist(self):
        # #2810 supersedes the admin-gated owner datalist: the wizard has no owner
        # field, so the Spaces controller never reads token names for one.
        content = _read(_SPACES)
        assert "_loadOwnerNames" not in content and "ownerNames" not in content
        assert "admin_list_tokens" not in content

    def test_already_exists_renders_inline_not_toast(self):
        content = _read(_SPACES)
        body = _function_body(content, r"async function _sendCreate\(state, args\)")
        assert "already_exists" in body
        assert "state.idError = message" in body
        assert "showToast" not in body[body.index("already_exists"):body.index("resp.status === 'partial'")]


class TestNoMockData:
    """No hardcoded numeric/string literal stands in for a tool response
    field (spot-checked keys: total, spaces_count, queued_jobs)."""

    FABRICATED_LITERAL_RE = re.compile(r"""["']?(total|spaces_count|queued_jobs)["']?\s*:\s*-?[0-9]""")

    def test_dashboard_has_no_fabricated_literals(self):
        content = _read(_DASHBOARD)
        assert not self.FABRICATED_LITERAL_RE.search(content)

    def test_spaces_has_no_fabricated_literals(self):
        content = _read(_SPACES)
        assert not self.FABRICATED_LITERAL_RE.search(content)


class TestForbiddenSinks:
    """Mirrors TestP81ForbiddenSinks (test_admin_console_security.py) for
    the two files that left _VIEW_STUB_FILES in this change."""

    def _files(self):
        return {"views-dashboard.js": _read(_DASHBOARD), "views-spaces.js": _read(_SPACES)}

    def test_no_document_write(self):
        for name, content in self._files().items():
            assert "document.write(" not in content, name

    def test_no_insertadjacenthtml(self):
        for name, content in self._files().items():
            assert "insertAdjacentHTML(" not in content, name

    def test_no_javascript_or_data_html_urls(self):
        for name, content in self._files().items():
            assert "javascript:" not in content, name
            assert "data:text/html" not in content, name


class TestEmojiGuard:
    """Mirrors TestP81EmojiGuard for the two files that left
    _VIEW_STUB_FILES in this change."""

    EMOJI_RE = re.compile(
        "["
        "\U0001F300-\U0001FAFF"
        "☀-➿"
        "]"
    )
    FORBIDDEN_LITERALS = ("✕", "⚠", "❌")  # visual X, warning, cross mark

    def test_no_emoji_in_new_view_files(self):
        for path in (_DASHBOARD, _SPACES):
            text = path.read_text(encoding="utf-8")
            hits = self.EMOJI_RE.findall(text)
            assert not hits, f"{path} contains emoji/pictographic code points: {hits}"
            for lit in self.FORBIDDEN_LITERALS:
                assert lit not in text, f"{path} contains forbidden literal {lit!r}"


class TestPreCommitReviewFixes:
    """Overlapping loads and stale-session results must not replace current UI.
    These tests pin ordering, identity and rendering boundaries."""

    def test_dashboard_has_no_health_probe_or_card(self):
        """#699 / §18.3: service health is the shell header's GET /health;
        the Dashboard neither calls system_health nor renders a health card."""
        content = _read(_DASHBOARD)
        assert "callTool('system_health'" not in content
        assert "checkPortalServices(" not in content
        assert "dashHealthCard" not in content and "portal:services-change" not in content


    def test_queue_guarantee_keeps_the_code_and_explains_durability(self):
        """The Dashboard and Space Activity retain the code and scope its help to queue durability."""
        dash = _read(_DASHBOARD)
        assert "PortalJobView.queueGuarantees(active.data?.lanes || [])" in dash
        assert "<code>${esc(code)}</code>" in dash
        assert "'best-effort'" not in dash
        model = _read(_STATIC_DIR / "js/admin/views-consolidation.js")
        assert "guaranteeView(lane.guarantee, 'queue')" in model
        assert "groups.get(label).codes.add(code)" in model
        guarantee = _function_body(model, r"function guaranteeView\([^)]*\)")
        assert "if (code === 'in_memory_best_effort') return { code," in guarantee
        assert "does not survive a restart" in guarantee
        activity = (_STATIC_DIR.parent.parent.parent / "frontend/portal/src/shell/space-base/Activity.jsx").read_text(encoding="utf-8")
        assert "guaranteeView(data.queue.guarantee, 'queue')" in activity
        assert "JSON.stringify(data.queue, null, 2)" in activity

    def test_activity_row_includes_job_id(self):
        """[MEDIUM] §5.2 names job_id as a consumed field of the activity
        widget; it must be present (copyable), not silently dropped."""
        content = _read(_DASHBOARD)
        body = _function_body(content, r"function _jobCard\(job\)")
        assert "job.job_id" in body

    def test_missing_count_fields_render_dash_not_zero(self):
        """[MEDIUM] §2.7/§5.0: never render unknown/missing data as a fake
        0 — an em dash (or unavailable state) only."""
        dash = _read(_DASHBOARD)
        assert "Number.isSafeInteger(value) && value >= 0" in dash
        assert "'Unavailable'" in dash
        assert "resp.total_spaces ?? 0" not in dash
        spaces = _read(_SPACES)
        assert "_number(space.live_notes_count) ?? '—'" in spaces
        assert "_number(space.bank_files_count) ?? '—'" in spaces

    def test_changelog_records_the_dashboard_and_spaces_release(self):
        """The released public history must retain this user-facing change."""
        changelog = (Path(__file__).parent.parent / "CHANGELOG.md").read_text(
            encoding="utf-8"
        )
        current_line = changelog.split("## Inherited Live Memory history", 1)[0]
        assert "Dashboard and Spaces views now show real data." in current_line

    def test_activity_href_escaped_at_the_html_sink(self):
        """[LOW] §7.3.3 R1/R2: every dynamic value interpolated into an
        attribute must pass through esc() at the sink, even when a URI
        encoder already neutralizes breakout characters."""
        content = _read(_DASHBOARD)
        body = _function_body(content, r"function _jobCard\(job\)")
        assert "esc('#/spaces/' + encodeURIComponent(job.space_id))" in body

    def test_spaces_has_a_manual_refresh_trigger(self):
        """[LOW] §5.3 lists "load + manual" as the Spaces table's refresh
        triggers; the view must expose an explicit manual refresh action."""
        content = _read(_SPACES)
        assert 'data-action="spaces-refresh"' in content
        render_body = _function_body(content, r"function render\(contentEl, params, ctx\)")
        assert 'data-action="spaces-refresh"' in render_body

    def test_created_space_offers_no_legacy_token_onboarding(self):
        """#1740: legacy token administration is removed, so a created space
        closes its dialog and no token form or token_message toast follows."""
        content = _read(_SPACES)
        body = _function_body(content, r"async function _sendCreate\(state, args\)")
        created = body[body.index("resp.status === 'created'"):body.index("resp.status === 'already_exists'")]
        assert "await _applyCreateSettings(state);" in created
        assert "else _completeCreate();" in created
        complete = _function_body(content, r"function _completeCreate\(\)")
        assert "_create = null;" in complete and "AdminRouter.refresh();" in complete
        assert "openAccessOnboarding" not in content
        assert "token_message" not in body


class TestPreCommitReviewRound2Fixes:
    """REST loads and space-detail actions keep their own sequence guards.
    Older continuations must not overwrite newer results."""

    def test_home_refresh_is_single_flight_and_owner_guarded(self):
        """The real shared controller provides exclusivity; the consumer guards paint."""
        content = _read(_DASHBOARD)
        assert "PortalRefresh.register({ refresh: _refreshHome" in content
        body = _function_body(content, r"async function _pass\(view, gen, \{ inventory, resetPage, isCurrent \}\)")
        assert "_home === view && _current(view.ctx) && view.generation === gen && isCurrent()" in body
        assert body.count("if (!current()) return") >= 3

    def test_spaces_table_load_has_a_sequence_guard(self):
        """[MEDIUM] Same race as above for _loadTable, plus the Refresh
        button did not disable itself while a load was in flight."""
        content = _read(_SPACES)
        assert "let _tableSeq = 0;" in content
        body = _function_body(content, r"async function _loadTable\(epochAtCall\)")
        assert "const seq = ++_tableSeq;" in body
        assert "seq !== _tableSeq" in body
        assert 'id="spacesRefreshBtn"' in content
        refresh_action = re.search(
            r"registerAction\('spaces-refresh', \(\) => \{(.*?)\n    \}\);", content, re.DOTALL,
        )
        assert refresh_action and "_loadTable(AdminRouter.epoch)" in refresh_action.group(1)
        assert "_setRefreshing(true)" in body
        assert "if (_pending || !_current(epochAtCall)) return;" in body


    def test_job_id_chip_has_full_value_tooltip_and_contract_truncation(self):
        """[LOW] copyable() itself emits no title attribute; the contract's
        truncation rule (§2.4.7) requires truncateMiddle(value, 10, 6) with
        the full value in a title tooltip."""
        content = _read(_DASHBOARD)
        body = _function_body(content, r"function _jobCard\(job\)")
        assert 'title="${esc(job.job_id)}"' in body
        assert "truncateMiddle(job.job_id, 10, 6)" in body


class TestPrLevelReviewFixes:
    """Unavailable data and failed requests retain usable, honest UI states.
    These tests cover filtering, errors and guarded rendering."""


    def test_f2_stale_create_space_does_not_close_a_newer_modal(self):
        """[MEDIUM] An answer that arrives after the operator left the page is
        dropped silently (#1876: the dialog is part of its page and a newer
        dialog has another id, so nothing can close or fill it)."""
        content = _read(_SPACES)
        body = _function_body(content, r"async function _sendCreate\(state, args\)")
        assert "if (_create !== state || AdminRouter.epoch !== state.epoch) return;" in body
        assert "showToast" not in body[: body.index("if (_create !== state")]


    def test_identity_expiry_remains_in_sidebar_without_duplicate_card(self):
        """Identity, including expiry, stays available in the shared shell."""
        dashboard = _read(_DASHBOARD)
        assert 'dashIdentityCard' not in dashboard
        shell = _read(_STATIC_DIR / "js/admin-app.js")
        body = re.search(r"function renderIdentityBlock\(identity\) \{(.*?)\n\}", shell, re.DOTALL)
        assert body
        assert "identity.expires_at" in body.group(1)
        assert "fmtTimestamp(identity.expires_at)" in body.group(1)

    def test_dashboard_lightweight_inventory_has_no_count_aggregates(self):
        """#633 owner contract supersedes #140 heavy Dashboard aggregates."""
        content = _read(_DASHBOARD)
        # #699 removed the "Accessible spaces" tile with the Instance overview.
        assert 'Accessible spaces' not in content and 'Instance overview' not in content
        # #2138 removed the separate batch eligibility inventory from Home.
        inventory = ''.join(_function_body(content, signature) for signature in (
            r"function _applySpaces\(resp\)", r"function _paintSpaces\(view\)",
            r"async function _pass\(view, gen, \{ inventory, resetPage, isCurrent \}\)",
        ))
        assert 'live_notes_count' not in inventory and 'bank_files_count' not in inventory
        assert content.count("callTool('space_list'") == content.count("callTool('space_list', { include_counts: false })") == 1
        assert 'Lifetime totals' in inventory

    def test_f7_space_id_error_wired_via_aria_describedby(self):
        """[LOW] The Space ID validation error is the DS Field's own error, so it
        is associated with the input and announced by the design system."""
        content = (_STATIC_DIR.parent.parent.parent / "frontend/portal/src/shell/SpacesView.jsx").read_text(encoding="utf-8")
        assert '<Field label="Space ID" required error={create.idError || validation || undefined}' in content

    def test_f7_dashboard_keeps_no_nested_interactive_health_card(self):
        """[LOW] The former health card nested a Retry button inside a button.
        #699 moved service health to the shell header; since #804 the header
        indicator is the one button that opens the read-only preview, so the
        status it wraps holds no control of its own."""
        content = _read(_DASHBOARD)
        assert 'dash-card-btn' not in content and 'dash-open-health' not in content
        shell = _read(_STATIC_DIR.parent.parent.parent / "frontend" / "portal" / "src" / "shell" / "PortalShell.jsx")
        status = re.search(r"\nfunction Health\(\{ health \}\) \{\n(.*?)\n\}\n", shell, re.DOTALL)
        assert status, "the header health status component is missing"
        assert "<Health health={state.health} />" in shell
        for control in ("<Button", "<button", "onClick", "data-action"):
            assert control not in status.group(1), control


class TestForbiddenVocabulary:
    """§8.2: forbidden non-claims tokens must never appear in UI strings."""

    FORBIDDEN = ("quorum", "hub topology", "permanent master", "leader runtime",
                 "CRDT", "multi-space merge", "parallel consolidation", "multi-tenant")

    def test_dashboard_and_spaces_avoid_forbidden_tokens(self):
        for path in (_DASHBOARD, _SPACES):
            text = path.read_text(encoding="utf-8").lower()
            for token in self.FORBIDDEN:
                assert token.lower() not in text, f"{path} contains forbidden token {token!r}"
