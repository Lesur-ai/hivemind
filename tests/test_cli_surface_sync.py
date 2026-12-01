# -*- coding: utf-8 -*-
"""
Regression tests for CLI/admin surface parity.

The web admin console calls MCP tools directly through /api/tool. The script
entry point delegates to Click, while the interactive shell has its own
dispatcher. These tests pin the critical bank supervision commands so future
tool additions do not silently land in one surface only.
"""

import asyncio
import inspect
import io
import json
import sys
from pathlib import Path

from click.testing import CliRunner
import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cli.commands import cli  # noqa: E402
from cli import commands, display, shell  # noqa: E402
import test_recette as recipe_runner  # noqa: E402


def test_cli_explicit_empty_token_suppresses_ambient_credentials(monkeypatch):
    headers = []
    monkeypatch.setattr(commands, '_run_tool',
                        lambda ctx, *args, **kwargs: headers.append(commands._client(ctx).headers))
    runner = CliRunner()
    env = {'MCP_TOKEN': 'synthetic-cli-token'}
    assert runner.invoke(cli, ['--token', '', 'whoami'], env=env).exit_code == 0
    assert runner.invoke(cli, ['whoami'], env=env).exit_code == 0
    assert headers == [{}, {'Authorization': 'Bearer synthetic-cli-token'}]


@pytest.mark.parametrize('raw,value', [('75', 75), ('0', 0), ('default', 'default')])
def test_auto_consolidation_click_and_shell_use_same_scoped_control(monkeypatch, raw, value):
    calls = []
    monkeypatch.setattr(commands, '_run_tool', lambda ctx, tool, args, renderer, json_flag=False: calls.append((tool, args)))
    result = CliRunner().invoke(cli, ['space', 'auto-consolidation', 'demo', '--threshold', raw])
    assert result.exit_code == 0, result.output
    assert calls == [('space_auto_consolidation', {'space_id': 'demo', 'threshold': value})]
    class Client:
        async def call_tool(self, tool, args):
            calls.append((tool, args))
            return {'status': 'ok'}
    asyncio.run(shell.dispatch(Client(), f'space auto-consolidation demo --threshold {raw}', False))
    assert calls == [calls[0], calls[0]]
    calls.clear()
    for bad in ('-1', 'invalid'):
        result = CliRunner().invoke(cli, ['space', 'auto-consolidation', 'demo', '--threshold', bad])
        assert result.exit_code == 2
        asyncio.run(shell.dispatch(Client(), f'space auto-consolidation demo --threshold {bad}', False))
    assert calls == []


def test_journal_list_and_show_reuse_single_authorized_tool(monkeypatch):
    calls = []
    monkeypatch.setattr(commands, '_run_tool', lambda ctx, tool, args, renderer, json_flag=False: calls.append((tool,args,json_flag)))
    runner = CliRunner()
    result = runner.invoke(cli, ['journal','list','demo','--file','facts.md','--section','## Status','--from','2026-10-01','--limit','3'])
    assert result.exit_code == 0, result.output
    assert calls[-1] == ('journal_query', dict(space_id='demo', text='', file='facts.md', section='## Status', **{'from':'2026-10-01','to':''}, limit=3), True)
    result = runner.invoke(cli, ['journal','show','demo','a'*64])
    assert result.exit_code == 0 and calls[-1] == ('journal_query',dict(space_id='demo',text='a'*64,limit=1),True)


def test_mcp_cli_entrypoint_delegates_to_click_cli():
    source = (ROOT / "scripts" / "mcp_cli.py").read_text(encoding="utf-8")

    assert "from cli.commands import cli" in source
    assert "cli()" in source


def _assert_async_demo_limitations(content: str, *, french: bool) -> None:
    heading = (
        "### Démonstrateur d'ingestion asynchrone — `test_async_ingest_e2e.py`"
        if french else "### Async-ingestion demonstrator — `test_async_ingest_e2e.py`"
    )
    assert heading in content
    content = content.split(heading, 1)[1].split("\n---", 1)[0]
    content = " ".join(content.split())
    assert "uv run python scripts/test_async_ingest_e2e.py --help" in content
    assert "confirm=True" in content
    assert "cancelled" in content
    assert "MCP_TOKEN" in content
    assert "recover_access_grants" in content
    assert "grants_cleaned" in content
    required = (
        ("pas d'un gate de validation de release", "espace conservé", "space client existant",
         "espaces existants déjà committés", "préfixe de bootstrap non committé")
        if french else
        ("not a release-validation gate", "space is retained", "existing customer space",
         "committed existing spaces", "uncommitted bootstrap prefix")
    )
    for phrase in required:
        assert phrase in content, f"missing demonstrator limitation: {phrase}"
    assert "Validated scenarios:" not in content
    assert "Scénarios validés :" not in content


@pytest.mark.parametrize("french", (False, True))
def test_public_async_demo_docs_disclose_evidence_limits(french):
    name = "README.fr.md" if french else "README.md"
    content = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    _assert_async_demo_limitations(content, french=french)


def test_async_demo_docs_guard_detects_deleted_warning():
    content = (ROOT / "scripts" / "README.md").read_text(encoding="utf-8")
    mutant = content.replace("not a release-validation gate", "a release-validation gate")
    with pytest.raises(AssertionError, match="missing demonstrator limitation"):
        _assert_async_demo_limitations(mutant, french=False)


@pytest.mark.parametrize("french", (False, True))
def test_async_demo_docs_guard_detects_missing_bootstrap_qualification(french):
    name = "README.fr.md" if french else "README.md"
    content = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    _assert_async_demo_limitations(content, french=french)
    phrase = "préfixe de bootstrap non committé" if french else "uncommitted bootstrap prefix"
    with pytest.raises(AssertionError, match="missing demonstrator limitation"):
        _assert_async_demo_limitations(content.replace(phrase, "bootstrap"), french=french)


def _assert_async_demo_changelog_qualification(content):
    release = content.split("## [1.5.0]", 1)[1].split("\n## [", 1)[0]
    entry = release.split("- **Safer local async-ingestion", 1)[1].split("\n\n", 1)[0]
    entry = " ".join(entry.split())
    for phrase in ("committed existing spaces", "uncommitted bootstrap prefix",
                   "does not prove that the prefix was previously empty"):
        assert phrase in entry, f"missing demonstrator qualification: {phrase}"


def test_async_demo_current_changelogs_disclose_bootstrap_qualification():
    paths = [ROOT / "CHANGELOG.md"]
    overlay = ROOT / "release" / "public-overlay" / "CHANGELOG.md"
    if overlay.exists():
        paths.append(overlay)
    for path in paths:
        content = path.read_text(encoding="utf-8")
        _assert_async_demo_changelog_qualification(content)
        mutant = content.replace("uncommitted bootstrap prefix", "bootstrap")
        with pytest.raises(AssertionError, match="missing demonstrator qualification"):
            _assert_async_demo_changelog_qualification(mutant)


class _AsyncDemoClient:
    """MCP dictionaries follow the space service and ingestion queue contracts."""

    def __init__(self, failure=None):
        self.failure = failure
        self.calls = []
        self.submissions = 0
        self.injections = []

    def inject(self, name, arguments):
        self.injections.append((name, self.submissions, arguments.get("job_id")))

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "system_health":
            return {"status": "healthy", "services": {"s3": {"status": "ok"}}}
        if name == "system_whoami":
            return {"status": "ok", "permissions": ["manage", "write", "read"]}
        if name == "space_create":
            if self.failure in ("already_exists", "partial", "create_error"):
                self.inject(name, arguments)
                return {"status": self.failure, "space_id": arguments["space_id"]}
            if self.failure == "create_exception":
                self.inject(name, arguments)
                raise RuntimeError("credential-bearing detail")
            return {"status": "created", "space_id": arguments["space_id"]}
        if name == "long_ingest_async":
            self.submissions += 1
            if self.failure == f"submit_{self.submissions}":
                self.inject(name, arguments)
                return {"status": "error", "items": []}
            return {"status": "ok", "batch_id": "batch", "total": 1, "errors": [], "items": [
                {"status": "queued", "job_id": f"job-{self.submissions}"}
            ]}
        if name == "long_ingest_status":
            job_id = arguments["job_id"]
            status = "cancelled" if job_id == "job-3" else "succeeded"
            if self.failure == "cancellation_race" and job_id == "job-3":
                self.inject(name, arguments)
                status = "succeeded"
            if self.failure == "cancel_timeout" and job_id == "job-3":
                self.inject(name, arguments)
                status = "running"
            if self.failure == "job_failed" and job_id == "job-1":
                self.inject(name, arguments)
                status = "failed"
            return {"job_id": job_id, "status": status, "progress_percent": 100}
        if name == "long_ingest_list":
            if self.failure == "listing_error":
                self.inject(name, arguments)
                return {"status": "error"}
            if self.failure == "missing_job":
                self.inject(name, arguments)
            jobs = [] if self.failure == "missing_job" else [{"job_id": "job-1"}]
            return {"status": "ok", "count": len(jobs), "jobs": jobs}
        if name == "long_ingest_cancel":
            if self.failure == "cancel_error":
                self.inject(name, arguments)
            return {"status": "error" if self.failure == "cancel_error" else "cancelling", "job_id": arguments["job_id"]}
        if name == "space_delete":
            if self.failure == "delete_partial":
                self.inject(name, arguments)
            return {"status": "partial" if self.failure == "delete_partial" else "deleted", "space_id": arguments["space_id"]}
        raise AssertionError(f"unexpected tool {name}")


def _assert_async_demo_failure_reached(client, tool, submissions, job_id):
    """A False result is evidence only after the intended fault was delivered."""
    assert client.injections, "targeted failure injection was not reached"
    assert set(client.injections) == {(tool, submissions, job_id)}
    assert client.submissions == submissions
    submitted = [arguments for name, arguments in client.calls if name == "long_ingest_async"]
    assert len(submitted) == submissions
    assert [args["documents"][0]["source_path"] for args in submitted] == [
        "docs/demo-architecture.md", "docs/demo-architecture.md", "docs/demo-draft.md",
    ][:submissions]
    assert [args["options"]["replace_existing"] for args in submitted] == [
        False, True, False,
    ][:submissions]
    name, arguments = client.calls[-1]
    assert name == tool, "failure did not stop at the targeted tool"
    assert arguments.get("job_id") == job_id
    if tool not in {"system_health", "system_whoami"}:
        assert arguments["space_id"] == "unused-demo"
    if job_id == "job-3" and tool == "long_ingest_status":
        assert ("long_ingest_cancel", {"space_id": "unused-demo", "job_id": "job-3"}) in client.calls
    if tool == "space_delete":
        assert arguments == {"space_id": "unused-demo", "confirm": True}


_ASYNC_DEMO_FAILURES = (
    ("already_exists", "space_create", 0, None),
    ("partial", "space_create", 0, None),
    ("create_error", "space_create", 0, None),
    ("create_exception", "space_create", 0, None),
    ("submit_1", "long_ingest_async", 1, None),
    ("submit_2", "long_ingest_async", 2, None),
    ("submit_3", "long_ingest_async", 3, None),
    ("job_failed", "long_ingest_status", 1, "job-1"),
    ("listing_error", "long_ingest_list", 1, None),
    ("missing_job", "long_ingest_list", 1, None),
    ("cancel_error", "long_ingest_cancel", 3, "job-3"),
    ("cancellation_race", "long_ingest_status", 3, "job-3"),
    ("cancel_timeout", "long_ingest_status", 3, "job-3"),
    ("delete_partial", "space_delete", 3, None),
)

_ASYNC_DEMO_SHAPE_FAILURES = (
    ("health_shape", "system_health", 0, None),
    ("whoami_error", "system_whoami", 0, None),
    ("wrong_space", "space_create", 0, None),
    ("wrong_job", "long_ingest_status", 1, "job-1"),
    ("changed_skipped", "long_ingest_status", 1, "job-1"),
    ("batch_errors", "long_ingest_async", 1, None),
    ("bad_items", "long_ingest_async", 1, None),
    ("missing_batch", "long_ingest_async", 1, None),
    ("bad_item_status", "long_ingest_async", 1, None),
    ("cancel_noop", "long_ingest_cancel", 3, "job-3"),
    ("cancel_identity", "long_ingest_cancel", 3, "job-3"),
    ("delete_identity", "space_delete", 3, None),
    ("status_timeout", "long_ingest_status", 1, "job-1"),
    ("transport_exception", "long_ingest_status", 1, "job-1"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", (True, False))
async def test_async_demo_uses_only_its_new_space_and_reports_bounded_evidence(monkeypatch, capsys, cleanup):
    import test_async_ingest_e2e as demo

    client = _AsyncDemoClient()
    monkeypatch.setattr(demo, "MCPClient", lambda **kwargs: client)
    monkeypatch.setattr(demo, "check_docker_containers", lambda: (True, []))
    token = "private-demo-credential-do-not-print"
    assert await demo.run_live_docker_demo("http://localhost:8080", token, "unused-demo", cleanup=cleanup)
    deletions = [(i, args) for i, (name, args) in enumerate(client.calls) if name == "space_delete"]
    assert len(deletions) == int(cleanup)
    if cleanup:
        assert deletions[0][1] == {"space_id": "unused-demo", "confirm": True}
        assert deletions[0][0] > max(i for i, (name, _) in enumerate(client.calls) if name == "long_ingest_status")
    create = next(args for name, args in client.calls if name == "space_create")
    assert set(create) <= {"space_id", "description", "rules", "owner"}
    output = capsys.readouterr().out
    assert token[:8] not in output
    assert "100%" not in output
    assert "activation atomique validés" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,tool,submissions,job_id", _ASYNC_DEMO_FAILURES)
async def test_async_demo_never_turns_an_ambiguous_result_into_success(
    monkeypatch, failure, tool, submissions, job_id,
):
    import test_async_ingest_e2e as demo

    client = _AsyncDemoClient(failure)
    monkeypatch.setattr(demo, "MCPClient", lambda **kwargs: client)
    monkeypatch.setattr(demo, "check_docker_containers", lambda: (True, []))
    assert not await demo.run_live_docker_demo(
        "http://localhost:8080", "test-token", "unused-demo", poll_interval=0.001,
        max_wait_seconds=0.05 if failure == "cancel_timeout" else 30.0,
    )
    _assert_async_demo_failure_reached(client, tool, submissions, job_id)
    if failure != "delete_partial":
        assert not any(name == "space_delete" for name, _ in client.calls)
    if failure in ("already_exists", "partial", "create_error", "create_exception"):
        assert not any(name == "long_ingest_async" for name, _ in client.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("case,tool,submissions,job_id", _ASYNC_DEMO_SHAPE_FAILURES)
async def test_async_demo_checks_identity_shape_and_call_deadlines(
    monkeypatch, capsys, case, tool, submissions, job_id,
):
    import test_async_ingest_e2e as demo

    class Client(_AsyncDemoClient):
        async def call_tool(self, name, arguments):
            result = await super().call_tool(name, arguments)
            if case == "health_shape" and name == "system_health":
                self.inject(name, arguments)
                return []
            if case == "whoami_error" and name == "system_whoami":
                self.inject(name, arguments)
                return {"status": "error", "permissions": ["admin"]}
            if case == "wrong_space" and name == "space_create":
                self.inject(name, arguments)
                result["space_id"] = "someone-elses-space"
            if name == "long_ingest_async":
                if case == "batch_errors":
                    self.inject(name, arguments)
                    result["errors"] = [{"error": "credential-bearing detail"}]
                if case == "bad_items":
                    self.inject(name, arguments)
                    result["items"] = [None]
                if case == "missing_batch":
                    self.inject(name, arguments)
                    result.pop("batch_id")
                if case == "bad_item_status":
                    self.inject(name, arguments)
                    result["items"][0]["status"] = "changed_skipped"
            if name == "long_ingest_status":
                if case == "wrong_job":
                    self.inject(name, arguments)
                    result["job_id"] = "other-job"
                if case == "changed_skipped":
                    self.inject(name, arguments)
                    result["status"] = "changed_skipped"
                if case == "status_timeout":
                    self.inject(name, arguments)
                    await asyncio.sleep(10)
                if case == "transport_exception":
                    self.inject(name, arguments)
                    raise RuntimeError("credential-bearing detail")
            if name == "long_ingest_cancel":
                if case == "cancel_noop":
                    self.inject(name, arguments)
                    return {"status": "noop", "job_status": "succeeded"}
                if case == "cancel_identity":
                    self.inject(name, arguments)
                    result["job_id"] = "other-job"
            if case == "delete_identity" and name == "space_delete":
                self.inject(name, arguments)
                result["space_id"] = "other-space"
            return result

    client = Client()
    monkeypatch.setattr(demo, "MCPClient", lambda **kwargs: client)
    monkeypatch.setattr(demo, "check_docker_containers", lambda: (True, []))
    # Wall-clock changes must not drive the polling deadline.
    monkeypatch.setattr(demo.time, "time", lambda: pytest.fail("wall clock used"))
    result = await asyncio.wait_for(demo.run_live_docker_demo(
        "http://localhost:8080", "credential-bearing detail", "unused-demo",
        max_wait_seconds=0.05 if case == "status_timeout" else 30.0, poll_interval=0.001,
    ), timeout=2.0 if case == "status_timeout" else 60.0)
    assert result is False
    _assert_async_demo_failure_reached(client, tool, submissions, job_id)
    if case != "delete_identity":
        assert not any(name == "space_delete" for name, _ in client.calls)
    assert "credential-bearing detail" not in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,tool,submissions,job_id", _ASYNC_DEMO_FAILURES)
async def test_async_demo_failure_tests_reject_premature_return(
    monkeypatch, failure, tool, submissions, job_id,
):
    import test_async_ingest_e2e as demo

    async def premature_failure(*args, **kwargs):
        return False

    monkeypatch.setattr(demo, "run_live_docker_demo", premature_failure)
    with pytest.raises(AssertionError, match="targeted failure injection was not reached"):
        await test_async_demo_never_turns_an_ambiguous_result_into_success(
            monkeypatch, failure, tool, submissions, job_id,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case,tool,submissions,job_id", _ASYNC_DEMO_SHAPE_FAILURES)
async def test_async_demo_shape_tests_reject_premature_return(
    monkeypatch, capsys, case, tool, submissions, job_id,
):
    import test_async_ingest_e2e as demo

    async def premature_failure(*args, **kwargs):
        return False

    monkeypatch.setattr(demo, "run_live_docker_demo", premature_failure)
    with pytest.raises(AssertionError, match="targeted failure injection was not reached"):
        await test_async_demo_checks_identity_shape_and_call_deadlines(
            monkeypatch, capsys, case, tool, submissions, job_id,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", (0, -1, float("inf"), float("nan")))
async def test_async_demo_rejects_unbounded_deadlines_before_preflight(monkeypatch, seconds):
    import test_async_ingest_e2e as demo

    monkeypatch.setattr(demo, "check_docker_containers", lambda: pytest.fail("preflight reached"))
    assert not await demo.run_live_docker_demo("http://localhost:8080", "token", "new", max_wait_seconds=seconds)


def test_click_exposes_stale_spaces_with_admin_console_contract():
    result = CliRunner().invoke(cli, ["bank", "stale-spaces", "--help"])

    assert result.exit_code == 0
    assert "--min-notes" in result.output
    assert "--min-age-days" in result.output
    assert "--space-ids" in result.output
    assert "--consolidate" in result.output
    assert "--all-agents" in result.output
    assert "--json" in result.output
    assert "mid_consolidate" in result.output


def test_click_consolidate_defaults_to_own_and_serializes_explicit_global(
    monkeypatch,
):
    captured = []

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        captured.append((tool_name, args, json_flag))

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    runner = CliRunner()

    own = runner.invoke(cli, ["bank", "consolidate", "proj"])
    all_agents = runner.invoke(
        cli, ["bank", "consolidate", "proj", "--all-agents", "--json"]
    )

    assert own.exit_code == 0, own.output
    assert all_agents.exit_code == 0, all_agents.output
    assert captured == [
        ("mid_consolidate", {"space_id": "proj"}, False),
        ("mid_consolidate", {"space_id": "proj", "agent": ""}, True),
    ]


def test_click_stale_all_agents_requires_consolidate():
    result = CliRunner().invoke(
        cli, ["bank", "stale-spaces", "--all-agents"]
    )

    assert result.exit_code == 2
    assert "--all-agents requires --consolidate" in result.output


class _RecipeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class _RecipeClient:
    def __init__(self, acknowledgement, statuses):
        self.acknowledgement = acknowledgement
        self.statuses = list(statuses)
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        if name == "bank_consolidate":
            return self.acknowledgement
        assert name == "bank_consolidation_status"
        if self.statuses:
            return self.statuses.pop(0)
        return {"status": "running", "job_id": args["job_id"]}


async def test_recipe_waits_from_async_ack_to_terminal_success():
    clock = _RecipeClock()
    client = _RecipeClient(
        {"status": "queued", "job_id": "consol_success"},
        [
            {"status": "running", "job_id": "consol_success"},
            {
                "status": "succeeded",
                "job_id": "consol_success",
                "result": {"status": "ok", "notes_processed": 3},
            },
        ],
    )

    outcome = await recipe_runner._consolidate_and_wait(
        client,
        "project-a",
        timeout_seconds=5,
        poll_interval_seconds=1,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert outcome["status"] == "succeeded"
    assert outcome["result"]["notes_processed"] == 3
    assert client.calls == [
        ("bank_consolidate", {"space_id": "project-a"}),
        ("bank_consolidation_status", {"job_id": "consol_success"}),
        ("bank_consolidation_status", {"job_id": "consol_success"}),
    ]


async def test_recipe_returns_terminal_failure_without_reenqueueing():
    clock = _RecipeClock()
    client = _RecipeClient(
        {"status": "running", "job_id": "consol_failed"},
        [
            {
                "status": "failed",
                "job_id": "consol_failed",
                "error": "provider rejected request",
                "result": {"status": "error", "message": "provider rejected"},
            }
        ],
    )

    outcome = await recipe_runner._consolidate_and_wait(
        client,
        "project-a",
        timeout_seconds=5,
        poll_interval_seconds=1,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert outcome["status"] == "failed"
    assert recipe_runner._consolidation_failure_detail(outcome) == (
        "provider rejected request"
    )
    assert [name for name, _ in client.calls] == [
        "bank_consolidate",
        "bank_consolidation_status",
    ]


async def test_recipe_consolidation_wait_is_bounded_and_reports_last_status():
    clock = _RecipeClock()
    client = _RecipeClient(
        {"status": "queued", "job_id": "consol_timeout"},
        [
            {"status": "running", "job_id": "consol_timeout"},
            {"status": "running", "job_id": "consol_timeout"},
        ],
    )

    outcome = await recipe_runner._consolidate_and_wait(
        client,
        "project-a",
        timeout_seconds=3,
        poll_interval_seconds=1,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert outcome == {
        "status": "timeout",
        "job_id": "consol_timeout",
        "last_status": "running",
        "message": (
            "consolidation job consol_timeout did not reach a terminal state "
            "within 3s (last status: running)"
        ),
    }
    assert [name for name, _ in client.calls].count(
        "bank_consolidation_status"
    ) == 2


async def test_recipe_rejects_ack_without_job_id_before_status_read():
    clock = _RecipeClock()
    client = _RecipeClient({"status": "running"}, [])

    outcome = await recipe_runner._consolidate_and_wait(
        client,
        "project-a",
        timeout_seconds=3,
        poll_interval_seconds=1,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert outcome["status"] == "invalid_ack"
    assert client.calls == [("bank_consolidate", {"space_id": "project-a"})]


async def test_recipe_hard_deadline_also_bounds_a_stuck_status_call():
    class StuckStatusClient:
        def __init__(self):
            self.calls = []

        async def call_tool(self, name, args):
            self.calls.append((name, args))
            if name == "bank_consolidate":
                return {"status": "running", "job_id": "consol_stuck"}
            await asyncio.Event().wait()

    # #1076: the recipe clock is injected so the deadline is deterministic.
    # With the real clock, a slow host could consume the whole 50 ms budget
    # between bank_consolidate and the first status call, and the recipe
    # would time out before exercising the bound on the stuck call. Here the
    # clock only advances on the recipe's own sleep, so the status call is
    # always issued with a positive remaining budget, and the hard deadline is
    # proven to bound it through asyncio.wait_for.
    clock = _RecipeClock()
    client = StuckStatusClient()
    outcome = await recipe_runner._consolidate_and_wait(
        client,
        "project-a",
        timeout_seconds=0.05,
        poll_interval_seconds=0.001,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert outcome["status"] == "timeout"
    assert outcome["job_id"] == "consol_stuck"
    assert outcome["last_status"] == "running"
    assert [name for name, _ in client.calls] == [
        "bank_consolidate",
        "bank_consolidation_status",
    ]
    # The deadline, not the poll loop, ended the wait: exactly one poll
    # interval elapsed on the recipe clock before the status call was bounded.
    assert clock.now == pytest.approx(0.001)


def test_recipe_three_e2e_paths_use_terminal_wait_helper():
    source = (ROOT / "scripts" / "test_recette.py").read_text(encoding="utf-8")

    for space_constant in ("RECETTE_SPACE", "QUALITE_SPACE", "GRAPH_SPACE"):
        assert (
            f"outcome = await _consolidate_and_wait(agent, {space_constant})"
            in source
        )
    assert source.count("outcome = await _consolidate_and_wait(agent,") == 3
    assert "no long-memory push was run" in source


def test_click_exposes_consolidation_queues():
    result = CliRunner().invoke(cli, ["bank", "consolidation-queues", "--help"])

    assert result.exit_code == 0
    assert "Show consolidation lanes per space" in result.output
    assert "SPACE_IDS" in result.output
    assert "--json" in result.output


def test_click_bank_delete_requires_confirm_and_forwards_true(monkeypatch):
    captured = []

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        captured.append((tool_name, args, renderer, json_flag))

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    runner = CliRunner()

    help_result = runner.invoke(cli, ["bank", "delete", "--help"])
    unconfirmed = runner.invoke(cli, ["bank", "delete", "proj", "progress.md"])
    confirmed = runner.invoke(
        cli, ["bank", "delete", "proj", "progress.md", "--confirm", "--json"]
    )

    assert help_result.exit_code == 0, help_result.output
    assert "--confirm" in help_result.output
    assert "manage" in help_result.output
    assert unconfirmed.exit_code == 0, unconfirmed.output
    assert confirmed.exit_code == 0, confirmed.output
    assert captured == [
        (
            "bank_delete",
            {"space_id": "proj", "filename": "progress.md", "confirm": True},
            display.show_bank_delete_result,
            True,
        )
    ]


def test_click_token_purge_guard_forwards_confirm_to_total_purge(monkeypatch):
    captured = []

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        captured.append((tool_name, args, json_flag))

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    runner = CliRunner()

    unconfirmed = runner.invoke(cli, ["token", "purge", "--all"])
    confirmed = runner.invoke(
        cli, ["token", "purge", "--all", "--confirm", "--json"]
    )

    assert unconfirmed.exit_code == 0, unconfirmed.output
    assert confirmed.exit_code == 0, confirmed.output
    assert captured == [
        ("admin_purge_tokens", {"revoked_only": False, "confirm": True}, True)
    ]


async def test_shell_destructive_bank_and_token_routes_require_and_forward_confirm():
    client = _ShellClient()

    await shell.dispatch(client, "bank delete proj progress.md", True)
    await shell.dispatch(client, "token purge --all", True)
    await shell.dispatch(client, "bank delete proj progress.md --confirm", True)
    await shell.dispatch(client, "token purge --all --confirm", True)

    assert client.calls == [
        (
            "bank_delete",
            {"space_id": "proj", "filename": "progress.md", "confirm": True},
        ),
        ("admin_purge_tokens", {"revoked_only": False, "confirm": True}),
    ]


def test_cli_help_uses_manage_and_routes_rules_updates_separately():
    runner = CliRunner()
    update_help = runner.invoke(cli, ["space", "update", "--help"])
    update_rules_help = runner.invoke(cli, ["space", "update-rules", "--help"])

    assert update_help.exit_code == 0, update_help.output
    assert "Rules remain immutable" not in update_help.output
    assert "space update-rules" in update_help.output
    assert update_rules_help.exit_code == 0, update_rules_help.output
    assert "manage permission required" in update_rules_help.output
    assert "admin only" not in update_rules_help.output

    for argv in (
        ["bank", "write", "--help"],
        ["bank", "repair", "--help"],
        ["bank", "compact", "--help"],
        ["graph", "use-local", "--help"],
    ):
        help_result = runner.invoke(cli, argv)
        assert help_result.exit_code == 0, help_result.output
        assert "manage" in help_result.output
        assert "admin" not in help_result.output

    for command in ("bank write", "bank delete", "bank repair", "bank compact"):
        assert "manage" in shell.SHELL_COMMANDS[command]
        assert "admin" not in shell.SHELL_COMMANDS[command]
    assert "manage" in shell.SHELL_COMMANDS["space update-rules"]
    assert "manage" in shell.SHELL_COMMANDS["graph use-local"]
    assert "--confirm" in shell.SHELL_COMMANDS["bank delete"]
    assert "--confirm" in shell.SHELL_COMMANDS["token purge"]
    assert "--recover-access-grants" in shell.SHELL_COMMANDS["space delete"]
    assert "token grants" in shell.SHELL_COMMANDS["space delete"]

    delete_help = runner.invoke(cli, ["space", "delete", "--help"])
    assert delete_help.exit_code == 0, delete_help.output
    assert "--recover-access-grants" in delete_help.output
    assert "remove its token grants" in delete_help.output


def test_public_cli_snippets_use_executable_current_syntax():
    readmes = [
        (ROOT / "scripts" / "README.md").read_text(encoding="utf-8"),
        (ROOT / "scripts" / "README.fr.md").read_text(encoding="utf-8"),
    ]
    for content in readmes:
        assert (
            'space create my-proj -d "Desc" --rules-file '
            "RULES/live-mem.standard.memory.bank.md"
        ) in content
        assert "backup list --space-id my-proj" in content
        assert "token purge [--all] --confirm" in content
        assert "http://localhost:8080" in content
        assert "http://localhost:8085" not in content

    for faq_name in ("FAQ.md", "FAQ.fr.md"):
        content = (ROOT / faq_name).read_text(encoding="utf-8")
        assert "hivemind> help" in content
        assert "live-mem>" not in content


def test_public_faq_pins_safe_space_delete_and_reuse_contract():
    english = (ROOT / "FAQ.md").read_text(encoding="utf-8")
    french = (ROOT / "FAQ.fr.md").read_text(encoding="utf-8")
    english_normalized = " ".join(english.split())
    french_normalized = " ".join(french.split())

    assert (
        "successful deletion removes the ID from every token allowlist"
        in english
    )
    assert "recover_access_grants=True" in english
    assert "intentional future pre-grant" in english
    assert (
        "deleting a space leaves historical token allowlists intact"
        not in english
    )
    assert "Even after a clean deletion" not in english
    assert (
        "Restoring a backup copies space objects only; it never restores "
        "token allowlists."
        in english_normalized
    )
    assert (
        "Never delete and recreate the restored space to repair access"
        in english_normalized
    )
    assert "active manager already scoped to that ID" in english_normalized
    assert "not caller-idempotent" in english_normalized
    assert "bootstrap has no persisted actor hash" in english_normalized
    assert "admin_update_token" in english_normalized

    assert "suppression réussie retire l'ID de toutes les allowlists" in french
    assert "recover_access_grants=True" in french
    assert "pré-grant futur intentionnel" in french
    assert (
        "supprimer un space conserve les allowlists historiques"
        not in french
    )
    assert "Même après une suppression propre" not in french
    assert (
        "Restaurer un backup recopie uniquement les objets du space"
        in french_normalized
    )
    assert (
        "Ne jamais supprimer puis recréer le space restauré pour réparer "
        "les accès"
        in french_normalized
    )
    assert "manager actif déjà scopé sur cet ID" in french_normalized
    assert "n'est pas idempotent pour le caller" in french_normalized
    assert "bootstrap n'a pas de hash d'acteur persisté" in french_normalized
    assert "admin_update_token" in french_normalized

    private_overlay_root = ROOT / "release" / "public-overlay"
    security = (ROOT / "docs" / "SECURITY.md").read_text(encoding="utf-8")
    deployment = (ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    mcp_spec = (ROOT / "docs" / "MCP_TOOLS_SPEC.md").read_text(
        encoding="utf-8"
    )
    security_normalized = " ".join(security.split())
    deployment_normalized = " ".join(deployment.split())
    mcp_spec_normalized = " ".join(mcp_spec.split())
    assert "Backup restoration is intentionally data-only" in security_normalized
    assert "target_token_hashes" in security
    assert "space_delete_grants_unconfirmed" in security
    assert "not caller-idempotent" in security_normalized
    assert "data-only recovery" in deployment_normalized
    assert (
        "Never delete/recreate the restored space" in deployment_normalized
    )
    assert (
        "Backup restoration copies space objects only" in mcp_spec_normalized
    )
    assert "Bootstrap has no persisted actor hash" in mcp_spec_normalized
    assert "admin_bulk_update_tokens" in mcp_spec_normalized
    assert "not caller-idempotent" in mcp_spec_normalized
    assert (
        "Do not delete and recreate a restored space" in mcp_spec_normalized
    )

    if private_overlay_root.exists():
        private_mcp_spec = (
            ROOT / "DESIGN" / "live-mem" / "MCP_TOOLS_SPEC.md"
        ).read_text(encoding="utf-8")
        private_mcp_spec_normalized = " ".join(private_mcp_spec.split())
        assert (
            "Backup restoration copies space objects only"
            in private_mcp_spec_normalized
        )
        assert (
            "Do not delete and recreate a restored space"
            in private_mcp_spec_normalized
        )
        assert "delete it first" not in private_mcp_spec
        assert "Bootstrap has no persisted actor hash" in private_mcp_spec_normalized
        assert "unsafe_recovery=True" in private_mcp_spec
        plan = (
            ROOT / "DESIGN" / "hivemind" / "PLAN-space-delete-grant-revocation.md"
        ).read_text(encoding="utf-8")
        assert "complete cleanup idempotently" not in plan
        assert "not caller-idempotent" in plan
        caller_idempotence_contracts = [
            ROOT / "DESIGN" / "live-mem" / "CONCURRENCY.md",
            ROOT / "DESIGN" / "live-mem" / "ARCHITECTURE.md",
            ROOT / "DESIGN" / "live-mem" / "S3_DATA_MODEL.md",
            ROOT
            / "docs"
            / "adr"
            / "0022-manage-delegation-and-space-provisioning.md",
        ]
        for contract in caller_idempotence_contracts:
            content = " ".join(
                contract.read_text(encoding="utf-8").split()
            )
            assert "not caller-idempotent" in content
            assert "admin/bootstrap repeat returns `not_found`" in content

    public_overlay = private_overlay_root / "CHANGELOG.md"
    if private_overlay_root.exists():
        assert public_overlay.exists()
        public_changelog_path = public_overlay
    else:
        public_changelog_path = ROOT / "CHANGELOG.md"
    public_changelog = public_changelog_path.read_text(encoding="utf-8")
    assert (
        "Deleting a space now revokes its token access grants."
        in public_changelog
    )
    assert "Backup restoration" in public_changelog
    assert "canonical hashes of affected tokens" in public_changelog


def test_shell_dispatcher_exposes_admin_console_bank_supervision_tools():
    assert "bank stale-spaces" in shell.SHELL_COMMANDS
    assert "bank consolidation-queues" in shell.SHELL_COMMANDS

    source = inspect.getsource(shell._handle_bank)
    assert 'sub == "stale-spaces"' in source
    assert 'sub == "consolidation-queues"' in source
    assert '"bank_stale_spaces"' in source
    assert '"bank_consolidation_queues"' in source
    assert '"mid_consolidate"' in source
    assert 'in ("ok", "running", "queued")' in source

    helper_source = inspect.getsource(commands._run_tool)
    assert '"running"' in helper_source
    assert '"queued"' in helper_source


def test_click_exposes_graph_use_local_and_forwards_canonical_tool(monkeypatch):
    captured = {}

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        captured.update(
            tool_name=tool_name,
            args=args,
            renderer=renderer,
            json_flag=json_flag,
        )

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    result = CliRunner().invoke(
        cli, ["graph", "use-local", "chat-engine", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert captured == {
        "tool_name": "long_disconnect",
        "args": {"space_id": "chat-engine", "use_embedded": True},
        "renderer": commands.show_graph_local,
        "json_flag": True,
    }


async def test_shell_graph_use_local_forwards_canonical_tool():
    client = _ShellClient()

    await shell.dispatch(client, "graph use-local chat-engine", True)

    assert client.calls == [
        (
            "long_disconnect",
            {"space_id": "chat-engine", "use_embedded": True},
        )
    ]


async def test_shell_graph_query_forwards_bounded_long_query():
    client = _ShellClient()

    await shell.dispatch(client, 'graph query alpha "what changed?"', True)
    await shell.dispatch(client, "graph query alpha routing --limit 25", True)
    await shell.dispatch(client, "graph query alpha routing --limit 0", True)
    await shell.dispatch(client, "graph query alpha routing --limit nope", True)

    assert "graph query" in shell.SHELL_COMMANDS
    assert client.calls == [
        (
            "long_query",
            {"space_id": "alpha", "query": "what changed?", "limit": 10},
        ),
        (
            "long_query",
            {"space_id": "alpha", "query": "routing", "limit": 25},
        ),
    ]


async def test_shell_consolidate_defaults_to_own_and_serializes_explicit_global():
    client = _ShellClient()

    await shell.dispatch(client, "bank consolidate proj", True)
    await shell.dispatch(client, "bank consolidate proj --all-agents", True)

    assert client.calls == [
        ("mid_consolidate", {"space_id": "proj"}),
        ("mid_consolidate", {"space_id": "proj", "agent": ""}),
    ]


async def test_consolidation_cli_paths_use_canonical_tool_over_real_sdk(monkeypatch):
    """Hidden legacy aliases must not be needed by any CLI consolidation path."""
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.mcpserver import MCPServer
    from cli.client import MCPClient
    from tests.test_mcp2_transport import _running_http

    mcp = MCPServer("canonical-consolidation-cli")
    calls = []

    @mcp.tool()
    async def mid_consolidate(space_id: str, agent: str | None = None) -> dict:
        args = {"space_id": space_id}
        if agent is not None:
            args["agent"] = agent
        calls.append(("mid_consolidate", args))
        return {"status": "queued" if agent is None else "running",
                "space_id": space_id, "job_id": "consol_sdk"}

    @mcp.tool()
    async def bank_stale_spaces(
        min_notes: int = 50, min_age_days: int = 7, space_ids: str = "",
    ) -> dict:
        calls.append(("bank_stale_spaces", {
            "min_notes": min_notes, "min_age_days": min_age_days,
            "space_ids": space_ids,
        }))
        return {"status": "ok", "spaces": [{"space_id": "proj"}]}

    shell_replies = []
    monkeypatch.setattr(shell, "show_json", shell_replies.append)
    async with _running_http(mcp.streamable_http_app()) as url:
        async with httpx2.AsyncClient() as http, streamable_http_client(
            f"{url}/mcp", http_client=http,
        ) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            discovered = {tool.name for tool in (await session.list_tools()).tools}
        assert discovered == {"mid_consolidate", "bank_stale_spaces"}
        client = MCPClient(url, timeout=5)
        for stale in (False, True):
            command = (["bank", "stale-spaces", "--consolidate",
                        "--min-notes", "3", "--min-age-days", "2", "--space-ids", "proj"]
                       if stale else ["bank", "consolidate", "proj"])
            for all_agents in (False, True):
                args = command + (["--all-agents"] if all_agents else [])
                expected_calls = []
                if stale:
                    expected_calls.append(("bank_stale_spaces", {
                        "min_notes": 3, "min_age_days": 2, "space_ids": "proj",
                    }))
                expected_calls.append(("mid_consolidate", {
                    "space_id": "proj", **({"agent": ""} if all_agents else {}),
                }))
                expected_ack = {"status": "running" if all_agents else "queued",
                                "space_id": "proj", "job_id": "consol_sdk"}
                calls.clear()
                result = await asyncio.to_thread(
                    CliRunner().invoke, cli,
                    ["--url", url, "--token", "cli-sdk-fixture", *args, "--json"],
                )
                assert result.exit_code == 0, result.output
                assert calls == expected_calls
                replies = []
                remaining = result.output.strip()
                while remaining:
                    reply, end = json.JSONDecoder().raw_decode(remaining)
                    replies.append(reply)
                    remaining = remaining[end:].strip()
                assert replies[-1] == expected_ack

                calls.clear()
                shell_replies.clear()
                await shell.dispatch(client, " ".join(args), True)
                assert calls == expected_calls
                assert shell_replies[-1] == expected_ack


def test_gc_click_help_exposes_exact_set_precondition():
    result = CliRunner().invoke(cli, ["gc", "--help"])

    assert result.exit_code == 0
    assert "--expected-eligible-set-token" in result.output
    assert "required for delete" in result.output


def test_gc_click_forwards_the_prior_dry_run_token(monkeypatch):
    captured = {}

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        captured.update(tool_name=tool_name, args=args, json_flag=json_flag)

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    token = "gc-set-v1:" + "a" * 64
    result = CliRunner().invoke(
        cli,
        [
            "gc",
            "--space-id",
            "proj",
            "--max-age-days",
            "9",
            "--confirm",
            "--delete-only",
            "--expected-eligible-set-token",
            token,
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured == {
        "tool_name": "admin_gc_notes",
        "args": {
            "space_id": "proj",
            "max_age_days": 9,
            "confirm": True,
            "delete_only": True,
            "expected_eligible_set_token": token,
        },
        "json_flag": True,
    }


def test_gc_click_refuses_unguarded_delete_modes_before_network():
    runner = CliRunner()

    no_confirm = runner.invoke(cli, ["gc", "--delete-only"])
    no_token = runner.invoke(cli, ["gc", "--confirm", "--delete-only"])
    negative_age = runner.invoke(cli, ["gc", "--max-age-days", "-1"])

    assert no_confirm.exit_code == 2
    assert "--delete-only requires --confirm" in no_confirm.output
    assert no_token.exit_code == 2
    assert "--expected-eligible-set-token" in no_token.output
    assert negative_age.exit_code == 2
    assert "--max-age-days must be >= 0" in negative_age.output


class _ShellClient:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return {"status": "ok"}


def test_click_live_group_routes_through_discoverable_short_tools(monkeypatch):
    calls = []

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        calls.append((tool_name, args, json_flag))

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    runner = CliRunner()

    note = runner.invoke(cli, ["live", "note", "proj", "progress", "done"])
    read = runner.invoke(cli, ["live", "read", "proj", "--limit", "12"])
    search = runner.invoke(cli, ["live", "search", "proj", "needle", "--limit", "7"])

    assert note.exit_code == read.exit_code == search.exit_code == 0
    assert calls == [
        (
            "short_note",
            {
                "space_id": "proj",
                "category": "progress",
                "content": "done",
                "tags": "",
            },
            False,
        ),
        (
            "short_read",
            {
                "space_id": "proj",
                "limit": 12,
                "category": "",
                "agent": "",
                "since": "",
            },
            False,
        ),
        (
            "short_search",
            {"space_id": "proj", "query": "needle", "limit": 7},
            False,
        ),
    ]


async def test_shell_live_group_routes_through_discoverable_short_tools():
    client = _ShellClient()

    await shell.dispatch(client, "live note proj progress done", True)
    await shell.dispatch(client, "live read proj", True)
    await shell.dispatch(client, "live search proj needle", True)

    assert client.calls == [
        (
            "short_note",
            {"space_id": "proj", "category": "progress", "content": "done"},
        ),
        ("short_read", {"space_id": "proj", "limit": 20}),
        ("short_search", {"space_id": "proj", "query": "needle"}),
    ]


async def test_gc_shell_forwards_token_and_rejects_missing_preconditions():
    token = "gc-set-v1:" + "b" * 64
    client = _ShellClient()

    await shell.dispatch(
        client,
        "gc --space-id proj --max-age-days 3 --confirm --delete-only "
        f"--expected-eligible-set-token {token}",
        True,
    )
    await shell.dispatch(client, "gc --delete-only", True)
    await shell.dispatch(client, "gc --confirm --delete-only", True)
    await shell.dispatch(client, "gc --confirm --space-id", True)
    await shell.dispatch(client, "gc --confirm --space-id --delete-only", True)
    await shell.dispatch(client, "gc --max-age-days not-an-int", True)

    assert client.calls == [
        (
            "admin_gc_notes",
            {
                "space_id": "proj",
                "max_age_days": 3,
                "confirm": True,
                "delete_only": True,
                "expected_eligible_set_token": token,
            },
        )
    ]


def _invoke_click_token_create(monkeypatch, identity, argv, create_result=None):
    calls = []

    class FakeClient:
        def __init__(self, url, token):
            assert url
            assert token is not None

        async def call_tool(self, tool_name, args):
            calls.append((tool_name, args))
            if tool_name == "system_whoami":
                return identity
            assert tool_name in {"token_create", "admin_create_token"}
            return create_result or {
                "status": "created",
                "name": args["name"],
                "permissions": args["permissions"].split(","),
            }

    monkeypatch.setattr(commands, "MCPClient", FakeClient)
    result = CliRunner().invoke(cli, ["token", "create", *argv])
    return result, calls


def test_token_create_click_routes_from_live_identity_for_every_target_profile(
    monkeypatch,
):
    cases = [
        (
            {
                "status": "ok",
                "auth_type": "token",
                "permissions": ["read", "write", "manage", "admin"],
            },
            [
                "writer",
                "-p",
                "read,write",
                "--space-ids",
                "project-a",
                "--expires-in-days",
                "7",
                "--json",
            ],
            "admin_create_token",
            {
                "name": "writer",
                "permissions": "read,write",
                "expires_in_days": 7,
                "email": "",
                "space_ids": "project-a",
            },
        ),
        (
            {"status": "ok", "auth_type": "bootstrap", "permissions": []},
            ["root", "-p", "read,write,manage,admin", "--json"],
            "admin_create_token",
            {
                "name": "root",
                "permissions": "read,write,manage,admin",
                "expires_in_days": 0,
                "email": "",
                "space_ids": "",
            },
        ),
        (
            {
                "status": "ok",
                "auth_type": "token",
                "permissions": ["read", "write", "manage"],
            },
            ["writer", "-p", "read,write", "--email", "w@example.test", "--json"],
            "token_create",
            {
                "name": "writer",
                "permissions": "read,write",
                "expires_in_days": 0,
                "email": "w@example.test",
            },
        ),
    ]

    for identity, argv, expected_tool, expected_args in cases:
        result, calls = _invoke_click_token_create(monkeypatch, identity, argv)
        assert result.exit_code == 0, result.output
        assert calls == [
            ("system_whoami", {}),
            (expected_tool, expected_args),
        ]


def test_token_create_click_manager_never_reaches_admin_or_initial_scope(
    monkeypatch,
):
    identity = {
        "status": "ok",
        "auth_type": "token",
        "permissions": ["read", "write", "manage"],
    }
    admin_result, admin_calls = _invoke_click_token_create(
        monkeypatch,
        identity,
        ["root", "-p", "read,write,manage,admin"],
    )
    scoped_result, scoped_calls = _invoke_click_token_create(
        monkeypatch,
        identity,
        ["writer", "-p", "read,write", "--space-ids", "project-a"],
    )

    assert admin_result.exit_code == 2
    assert "admin token requires an admin/bootstrap caller" in admin_result.output
    assert scoped_result.exit_code == 2
    assert "space invite <space_id> <full_hash>" in scoped_result.output
    assert admin_calls == [("system_whoami", {})]
    assert scoped_calls == [("system_whoami", {})]
    assert not any(name.startswith("admin_") for name, _ in admin_calls + scoped_calls)


def test_token_create_click_rejects_scope_on_admin_target(monkeypatch):
    result, calls = _invoke_click_token_create(
        monkeypatch,
        {
            "status": "ok",
            "auth_type": "token",
            "permissions": ["read", "write", "manage", "admin"],
        },
        [
            "root",
            "-p",
            "read,write,manage,admin",
            "--space-ids",
            "project-a",
        ],
    )
    assert result.exit_code == 2
    assert "token-store v2 persists space_ids=[]" in result.output
    assert calls == [("system_whoami", {})]


def test_token_created_renderer_surfaces_scope_normalization_and_warning():
    payload = {
        "status": "created",
        "name": "root",
        "token": "lm_secret",
        "token_hash": "sha256:" + "a" * 64,
        "permissions": ["read", "write", "manage", "admin"],
        "space_ids": [],
        "info": "admin scope normalized to empty",
        "warning_no_access": "synthetic warning",
    }
    with display.console.capture() as capture:
        display.show_token_created(payload)
    rendered = capture.get()
    assert "admin scope normalized to empty" in rendered
    assert "synthetic warning" in rendered


def test_token_update_renderer_and_both_cli_paths_surface_server_guidance():
    payload = {
        "status": "ok",
        "message": "Token updated",
        "info": "admin scope normalized to empty",
        "warning_no_access": "token has no readable space",
    }
    with display.console.capture() as capture:
        display.show_token_updated(payload)
    rendered = capture.get()
    assert "Token updated" in rendered
    assert "admin scope normalized to empty" in rendered
    assert "token has no readable space" in rendered

    assert "show_token_updated" in inspect.getsource(
        commands.token_update_cmd.callback
    )
    assert "show_token_updated(result)" in inspect.getsource(shell._handle_token)


def test_token_create_click_non_manager_stops_after_identity_probe(monkeypatch):
    result, calls = _invoke_click_token_create(
        monkeypatch,
        {"status": "ok", "auth_type": "token", "permissions": ["read", "write"]},
        ["writer", "-p", "read,write"],
    )

    assert result.exit_code == 2
    assert "requires a manage or admin/bootstrap caller" in result.output
    assert calls == [("system_whoami", {})]


def test_space_invite_click_requires_and_forwards_full_hash(monkeypatch):
    calls = []

    def fake_run_tool(ctx, tool_name, args, renderer, json_flag=False):
        calls.append((tool_name, args, json_flag))

    monkeypatch.setattr(commands, "_run_tool", fake_run_tool)
    full_hash = "sha256:" + "a" * 64
    runner = CliRunner()
    ok = runner.invoke(cli, ["space", "invite", "project-a", full_hash, "--json"])
    bad = runner.invoke(cli, ["space", "invite", "project-a", "sha256:abcd"])
    bare = runner.invoke(cli, ["space", "invite", "project-a", "a" * 64])
    uppercase = runner.invoke(cli, ["space", "invite", "project-a", "sha256:" + "A" * 64])

    assert ok.exit_code == 0, ok.output
    assert calls == [
        (
            "space_invite_token",
            {"space_id": "project-a", "token_hash": full_hash},
            True,
        )
    ]
    assert bad.exit_code == 2
    assert "must be canonical" in bad.output
    assert bare.exit_code == 2
    assert uppercase.exit_code == 2
    assert len(calls) == 1


class _RoleRoutingShellClient:
    def __init__(self, identity):
        self.identity = identity
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        if name == "system_whoami":
            return self.identity
        if name in {"token_create", "admin_create_token"}:
            return {"status": "created", "permissions": args["permissions"].split(",")}
        return {"status": "ok", "space_id": args.get("space_id"), "added": True}


async def test_shell_matches_click_role_routing_and_invite_grammar():
    manager = _RoleRoutingShellClient(
        {
            "status": "ok",
            "auth_type": "token",
            "permissions": ["read", "write", "manage"],
        }
    )
    admin = _RoleRoutingShellClient(
        {
            "status": "ok",
            "auth_type": "token",
            "permissions": ["read", "write", "manage", "admin"],
        }
    )
    bootstrap = _RoleRoutingShellClient(
        {"status": "ok", "auth_type": "bootstrap", "permissions": []}
    )
    writer = _RoleRoutingShellClient(
        {"status": "ok", "auth_type": "token", "permissions": ["read", "write"]}
    )
    full_hash = "sha256:" + "b" * 64

    await shell.dispatch(manager, "token create writer -p read,write", True)
    await shell.dispatch(
        manager,
        "token create root -p read,write,manage,admin --space-ids project-a",
        True,
    )
    await shell.dispatch(
        manager,
        "token create scoped -p read,write --space-ids project-a",
        True,
    )
    await shell.dispatch(manager, f"space invite project-a {full_hash}", True)
    await shell.dispatch(manager, "space invite project-a sha256:short", True)
    await shell.dispatch(manager, f"space invite project-a {'b' * 64}", True)
    await shell.dispatch(manager, f"space invite project-a sha256:{'B' * 64}", True)
    await shell.dispatch(
        admin,
        "token create writer -p read,write --space-ids project-a",
        True,
    )
    await shell.dispatch(
        admin,
        "token create root -p read,write,manage,admin --space-ids project-a",
        True,
    )
    await shell.dispatch(
        bootstrap,
        "token create root -p read,write,manage,admin",
        True,
    )
    await shell.dispatch(writer, "token create child -p read", True)

    assert manager.calls == [
        ("system_whoami", {}),
        ("token_create", {"name": "writer", "permissions": "read,write"}),
        ("system_whoami", {}),
        ("system_whoami", {}),
        (
            "space_invite_token",
            {"space_id": "project-a", "token_hash": full_hash},
        ),
    ]
    assert not any(name.startswith("admin_") for name, _ in manager.calls)
    assert admin.calls == [
        ("system_whoami", {}),
        (
            "admin_create_token",
            {
                "name": "writer",
                "permissions": "read,write",
                "space_ids": "project-a",
            },
        ),
        ("system_whoami", {}),
    ]
    assert bootstrap.calls == [
        ("system_whoami", {}),
        (
            "admin_create_token",
            {
                "name": "root",
                "permissions": "read,write,manage,admin",
                "space_ids": "",
            },
        ),
    ]
    assert writer.calls == [("system_whoami", {})]


def test_click_manager_surfaces_partial_recovery_credential_without_admin_call(
    monkeypatch,
):
    payload = {
        "status": "partial",
        "recovery_required": True,
        "token": "lm_uncertain",
        "token_hash": "sha256:" + "c" * 64,
    }
    rendered = []
    monkeypatch.setattr(commands, "show_token_created", rendered.append)
    result, calls = _invoke_click_token_create(
        monkeypatch,
        {
            "status": "ok",
            "auth_type": "token",
            "permissions": ["read", "write", "manage"],
        },
        ["uncertain", "-p", "read,write"],
        create_result=payload,
    )

    assert result.exit_code == 0, result.output
    assert rendered == [payload]
    assert [name for name, _ in calls] == ["system_whoami", "token_create"]


def test_click_space_create_surfaces_actionable_partial_recovery(monkeypatch):
    payload = {
        "status": "partial",
        "space_id": "project-a",
        "recovery_required": True,
        "message": "commit marker not confirmed",
        "recovery": {"retry_safe": True, "action": "retry identical request"},
    }
    recovery_rendered = []
    success_rendered = []

    class FakeClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, tool_name, args):
            assert tool_name == "space_create"
            return payload

    monkeypatch.setattr(commands, "MCPClient", FakeClient)
    monkeypatch.setattr(commands, "show_space_created", success_rendered.append)
    monkeypatch.setattr(
        commands, "show_space_create_recovery", recovery_rendered.append
    )
    result = CliRunner().invoke(
        cli,
        ["space", "create", "project-a", "--rules", "# Rules"],
    )

    assert result.exit_code == 1, result.output
    assert recovery_rendered == [payload]
    assert success_rendered == []


def test_click_bank_compact_uses_structured_failure_renderer(monkeypatch):
    partial = {
        "status": "partial",
        "recovery_required": True,
        "failure_reason": "compaction_apply_recovery_unverified",
        "total_size_after": None,
        "failed_phase": "apply",
        "rollback_outcome": "unverified",
        "preimage_id": "project-a/2026-08-18T12-00-00-deadbeef",
        "failures": [{"filename": "facts.md", "error": "compaction_apply_failed"}],
        "files": [{"filename": "facts.md", "source_sha256": "a" * 64}],
        "remediation": "Inspect the retained preimage; do not retry automatically.",
    }
    failed = {
        "status": "error",
        "failure_reason": "compaction_prepare_failed",
        "failures": [{"filename": "facts.md", "error": "invalid_compaction_json"}],
        "remediation": "Correct the document before retrying.",
    }
    responses = [partial, failed]
    structured, successes, generic_errors = [], [], []

    class FakeClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, name, args):
            assert name == "bank_compact"
            assert args == {"space_id": "project-a", "dry_run": True}
            return responses.pop(0)

    monkeypatch.setattr(commands, "MCPClient", FakeClient)
    monkeypatch.setattr(
        commands, "show_bank_compact_failure", structured.append, raising=False
    )
    monkeypatch.setattr(
        commands, "show_bank_compact_result", successes.append, raising=False
    )
    monkeypatch.setattr(commands, "show_error", generic_errors.append)

    runner = CliRunner()
    partial_result = runner.invoke(cli, ["bank", "compact", "project-a"])
    failed_result = runner.invoke(cli, ["bank", "compact", "project-a"])

    assert partial_result.exit_code == failed_result.exit_code == 1
    assert structured == [partial, failed]
    assert successes == []
    assert generic_errors == []


def test_click_bank_compact_conflict_is_not_rendered_as_failure(monkeypatch):
    conflict = {
        "status": "conflict",
        "message": "Compaction is already running for project-a",
    }
    structured, successes, generic_errors = [], [], []

    class FakeClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, name, args):
            assert name == "bank_compact"
            assert args == {"space_id": "project-a", "dry_run": True}
            return conflict

    monkeypatch.setattr(commands, "MCPClient", FakeClient)
    monkeypatch.setattr(
        commands, "show_bank_compact_failure", structured.append, raising=False
    )
    monkeypatch.setattr(
        commands, "show_bank_compact_result", successes.append, raising=False
    )
    monkeypatch.setattr(commands, "show_error", generic_errors.append)

    result = CliRunner().invoke(cli, ["bank", "compact", "project-a"])

    assert result.exit_code == 1, result.output
    assert structured == []
    assert successes == []
    assert generic_errors == [conflict["message"]]


def test_click_generic_conflict_fallback_is_operation_neutral(monkeypatch):
    """The shared CLI helper must not call a message-less lock a compaction."""

    generic_errors, successes = [], []

    class ConflictClient:
        def __init__(self, url, token):
            assert (url, token) == ("http://localhost", "token")

        async def call_tool(self, name, args):
            assert (name, args) == ("bank_consolidate", {"space_id": "project-a"})
            return {"status": "conflict"}

    monkeypatch.setattr(commands, "MCPClient", ConflictClient)
    monkeypatch.setattr(commands, "show_error", generic_errors.append)

    exit_codes = []
    ctx = type("Context", (), {
        "obj": {"url": "http://localhost", "token": "token"},
        "exit": lambda _self, code: exit_codes.append(code),
    })()
    commands._run_tool(
        ctx,
        "bank_consolidate",
        {"space_id": "project-a"},
        successes.append,
    )

    assert successes == []
    assert generic_errors == ["Operation is currently busy"]
    assert exit_codes == [1]


def test_bank_compact_failure_renderer_keeps_recovery_non_success_and_safe(
    monkeypatch,
):
    stream = io.StringIO()
    monkeypatch.setattr(
        display,
        "console",
        display.Console(file=stream, color_system=None, width=180),
    )
    payload = {
        "status": "partial",
        "recovery_required": True,
        "failure_reason": "compaction_apply_recovery_unverified",
        "total_size_after": None,
        "failed_phase": "apply",
        "rollback_outcome": "unverified",
        "preimage_id": "project-a/2026-08-18T12-00-00-deadbeef",
        "failures": [
            {
                "filename": "facts[unsafe].md",
                "error": "ambiguous_or_missing_compaction_target",
                "operation_index": 3,
                "target_resolution": "missing",
                "target_match_count": 0,
                "target_heading_sha256": "a" * 64,
                "heading": "CLI_RAW_COMPLETION_SECRET_4f27",
            }
        ],
        "files": [{"filename": "facts[unsafe].md", "source_sha256": "a" * 64}],
        "remediation": "Inspect the retained preimage; do not retry automatically.",
        "message": "A [server] message",
    }

    display.show_bank_compact_failure(payload)

    output = stream.getvalue()
    assert "Recovery Required (not successful)" in output
    assert "failure_reason: compaction_apply_recovery_unverified" in output
    assert "total_size_after: unknown / not asserted" in output
    assert "failed_phase: apply" in output
    assert "rollback_outcome: unverified" in output
    assert "preimage_id: project-a/2026-08-18T12-00-00-deadbeef" in output
    assert "facts[unsafe].md" in output
    assert "operation_index=3" in output
    assert "target_resolution=missing" in output
    assert "target_match_count=0" in output
    assert "target_heading_sha256=" + "a" * 64 in output
    assert "CLI_RAW_COMPLETION_SECRET_4f27" not in output
    assert "source_sha256=" + "a" * 64 in output
    assert "No automatic retry or restore was performed." in output
    assert "Bank Compact" not in output


def test_consolidation_job_renderer_shows_the_bank_size_advisory_only(monkeypatch):
    """An older result without automatic maintenance still shows its size advisory."""
    stream = io.StringIO()
    monkeypatch.setattr(
        display,
        "console",
        display.Console(file=stream, color_system=None, width=180),
    )
    display.show_consolidation_job(
        {
            "status": "failed",
            "job_id": "consol_123",
            "space_id": "project-a",
            "agent": "alice",
            "requested_by": "alice",
            "queue_position": 0,
            "error": "Consolidation stopped safely.",
            "result": {
                "bank_size_advisory": [
                    {
                        "filename": "facts.md",
                        "utf8_bytes": 40000,
                        "max_size": 35000,
                        "content": "CLI_JOB_RAW_COMPLETION_SECRET_9a31",
                    }
                ]
            },
        }
    )

    output = stream.getvalue()
    assert "Bank size advisory" in output
    assert "facts.md" in output and "40000" in output and "35000" in output
    assert "measured before consolidation" in output
    assert "Compaction failures" not in output
    assert "CLI_JOB_RAW_COMPLETION_SECRET_9a31" not in output


def test_bank_compact_success_renderer_does_not_invent_nullable_post_size(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(
        display,
        "console",
        display.Console(file=stream, color_system=None, width=180),
    )

    display.show_bank_compact_result(
        {
            "status": "ok",
            "dry_run": False,
            "space_id": "project-a",
            "files_total": 1,
            "files_over_limit": 1,
            "total_size_before": 400,
            "total_size_after": None,
            "files": [
                {
                    "filename": "facts.md",
                    "size": 400,
                    "max_size": 100,
                    "source_sha256": "a" * 64,
                    "result_sha256": "b" * 64,
                    "ratio": 4.0,
                    "over_limit": True,
                    "compacted_size": 60,
                }
            ],
        }
    )

    output = stream.getvalue()
    assert "UTF-8 bytes" in output
    assert "unknown / not asserted" in output
    assert "Source SHA-256" in output
    assert "Result SHA-256" in output


def test_space_recovery_renderer_preserves_typed_values_and_is_not_success(
    monkeypatch,
):
    stream = io.StringIO()
    monkeypatch.setattr(
        display,
        "console",
        display.Console(file=stream, color_system=None, width=180),
    )
    action = "Inspect [exact] prefix; do not retry & do not delete."

    display.show_space_create_recovery(
        {
            "status": "partial",
            "space_id": "project-a",
            "recovery_required": True,
            "message": "commit marker not confirmed",
            "recovery": {"retry_safe": False, "action": action},
        }
    )

    output = stream.getvalue()
    assert "Recovery Required (not successful)" in output
    assert "recovery.retry_safe: false" in output
    assert f"recovery.action: {action}" in output
    assert "commit marker not confirmed" in output
    assert "Space Created" not in output


async def test_shell_surfaces_partial_recovery_credential(monkeypatch):
    payload = {
        "status": "partial",
        "recovery_required": True,
        "token": "lm_uncertain",
        "token_hash": "sha256:" + "d" * 64,
        "permissions": ["read", "write"],
    }
    rendered = []

    class PartialClient:
        async def call_tool(self, name, args):
            if name == "system_whoami":
                return {
                    "status": "ok",
                    "auth_type": "token",
                    "permissions": ["read", "write", "manage"],
                }
            assert name == "token_create"
            return payload

    monkeypatch.setattr(shell, "show_token_created", rendered.append)
    await shell.dispatch(PartialClient(), "token create uncertain -p read,write", False)

    assert rendered == [payload]


async def test_shell_bank_compact_uses_structured_failure_renderer(monkeypatch):
    payload = {
        "status": "partial",
        "recovery_required": True,
        "failure_reason": "compaction_apply_recovery_unverified",
        "total_size_after": None,
        "preimage_id": "project-a/2026-08-18T12-00-00-deadbeef",
        "failures": [{"filename": "facts.md", "error": "compaction_apply_failed"}],
        "remediation": "Inspect the retained preimage; do not retry automatically.",
    }
    structured, successes, generic_errors = [], [], []

    class PartialClient:
        async def call_tool(self, name, args):
            assert name == "bank_compact"
            assert args == {"space_id": "project-a", "dry_run": True}
            return payload

    monkeypatch.setattr(
        shell, "show_bank_compact_failure", structured.append, raising=False
    )
    monkeypatch.setattr(shell, "show_bank_compact_result", successes.append)
    monkeypatch.setattr(shell, "show_error", generic_errors.append)
    await shell.dispatch(PartialClient(), "bank compact project-a", False)

    assert structured == [payload]
    assert successes == []
    assert generic_errors == []


async def test_shell_bank_compact_conflict_is_not_rendered_as_failure(monkeypatch):
    conflict = {
        "status": "conflict",
        "message": "Compaction is already running for project-a",
    }
    structured, successes, generic_errors = [], [], []

    class ConflictClient:
        async def call_tool(self, name, args):
            assert name == "bank_compact"
            assert args == {"space_id": "project-a", "dry_run": True}
            return conflict

    monkeypatch.setattr(
        shell, "show_bank_compact_failure", structured.append, raising=False
    )
    monkeypatch.setattr(shell, "show_bank_compact_result", successes.append)
    monkeypatch.setattr(shell, "show_error", generic_errors.append)
    await shell.dispatch(ConflictClient(), "bank compact project-a", False)

    assert structured == []
    assert successes == []
    assert generic_errors == [conflict["message"]]


async def test_shell_space_partial_uses_only_recovery_renderer(monkeypatch):
    payload = {
        "status": "partial",
        "space_id": "project-a",
        "recovery_required": True,
        "message": "commit marker not confirmed",
        "recovery": {"retry_safe": True, "action": "retry identical request"},
    }
    recovery_rendered = []
    success_rendered = []

    class PartialClient:
        async def call_tool(self, name, args):
            assert name == "space_create"
            return payload

    monkeypatch.setattr(shell, "show_space_create_recovery", recovery_rendered.append)
    monkeypatch.setattr(shell, "show_space_created", success_rendered.append)
    await shell.dispatch(
        PartialClient(), "space create project-a description rules", False
    )

    assert recovery_rendered == [payload]
    assert success_rendered == []


def test_click_space_delete_partial_uses_only_recovery_renderer(monkeypatch):
    payload = {
        "status": "partial",
        "space_id": "project-a",
        "recovery_required": True,
        "message": "payload deletion unconfirmed",
        "files_total": 9,
        "files_deleted": 4,
        "failed_keys": ["project-a/live/a.md"],
        "marker_preserved": True,
        "recovery": {"retry_safe": True, "action": "retry identical request"},
    }
    calls = []
    recovery_rendered = []
    success_rendered = []

    class PartialClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, name, args):
            calls.append((name, args))
            return payload

    monkeypatch.setattr(commands, "MCPClient", PartialClient)
    monkeypatch.setattr(
        commands, "show_space_delete_recovery", recovery_rendered.append
    )
    monkeypatch.setattr(commands, "show_success", success_rendered.append)
    result = CliRunner().invoke(
        cli,
        [
            "space",
            "delete",
            "project-a",
            "--confirm",
            "--recover-access-grants",
        ],
    )

    assert result.exit_code == 1, result.output
    assert calls == [
        (
            "space_delete",
            {
                "space_id": "project-a",
                "confirm": True,
                "recover_access_grants": True,
            },
        )
    ]
    assert recovery_rendered == [payload]
    assert success_rendered == []


def test_click_space_delete_grants_only_recovery_is_not_reported_as_deletion(
    monkeypatch,
):
    payload = {
        "status": "grants_cleaned",
        "space_id": "project-a",
        "files_total": 0,
        "files_deleted": 0,
        "access_grants_removed": 3,
        "recovered": True,
    }
    calls = []
    successes = []

    class RecoveryClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, name, args):
            calls.append((name, args))
            return payload

    monkeypatch.setattr(commands, "MCPClient", RecoveryClient)
    monkeypatch.setattr(commands, "show_success", successes.append)
    result = CliRunner().invoke(
        cli,
        [
            "space",
            "delete",
            "project-a",
            "--confirm",
            "--recover-access-grants",
        ],
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "space_delete",
            {
                "space_id": "project-a",
                "confirm": True,
                "recover_access_grants": True,
            },
        )
    ]
    assert successes == ["Access grants for 'project-a' cleaned (3 grants)"]
    assert all("deleted" not in message.lower() for message in successes)


def test_click_space_delete_reports_deleted_files_and_grants(monkeypatch):
    payload = {
        "status": "deleted",
        "space_id": "project-a",
        "files_total": 4,
        "files_deleted": 4,
        "access_grants_removed": 3,
    }
    successes = []

    class DeletedClient:
        def __init__(self, url, token):
            pass

        async def call_tool(self, name, args):
            assert name == "space_delete"
            assert args == {"space_id": "project-a", "confirm": True}
            return payload

    monkeypatch.setattr(commands, "MCPClient", DeletedClient)
    monkeypatch.setattr(commands, "show_success", successes.append)
    result = CliRunner().invoke(
        cli,
        ["space", "delete", "project-a", "--confirm"],
    )

    assert result.exit_code == 0, result.output
    assert successes == ["Space 'project-a' deleted (4 files, 3 grants)"]


async def test_shell_space_delete_partial_never_retries_or_reports_success(
    monkeypatch,
):
    payload = {
        "status": "partial",
        "space_id": "project-a",
        "recovery_required": True,
        "message": "marker deletion unconfirmed",
        "files_total": 5,
        "files_deleted": 4,
        "failed_keys": ["project-a/_meta.json"],
        "marker_preserved": None,
        "recovery": {"retry_safe": True, "action": "retry the same space_id"},
    }
    calls = []
    recovery_rendered = []
    success_rendered = []

    class PartialClient:
        async def call_tool(self, name, args):
            calls.append((name, args))
            return payload

    monkeypatch.setattr(shell, "show_space_delete_recovery", recovery_rendered.append)
    monkeypatch.setattr(shell, "show_success", success_rendered.append)
    await shell.dispatch(PartialClient(), "space delete project-a --confirm", False)

    assert calls == [
        ("space_delete", {"space_id": "project-a", "confirm": True})
    ]
    assert recovery_rendered == [payload]
    assert success_rendered == []


async def test_shell_space_delete_confirmation_preserves_recovery_flag_and_warns(
    monkeypatch,
):
    warnings = []

    class NeverCalledClient:
        async def call_tool(self, name, args):
            raise AssertionError((name, args))

    monkeypatch.setattr(shell, "show_warning", warnings.append)
    await shell.dispatch(
        NeverCalledClient(),
        "space delete project-a --recover-access-grants",
        False,
    )

    assert any(
        "space delete project-a --confirm --recover-access-grants" in message
        for message in warnings
    )
    assert any("_system/tokens.json" in message for message in warnings)


async def test_shell_space_delete_renders_grants_only_and_deleted_successes(
    monkeypatch,
):
    responses = [
        {
            "status": "grants_cleaned",
            "space_id": "project-a",
            "files_total": 0,
            "files_deleted": 0,
            "access_grants_removed": 3,
            "recovered": True,
        },
        {
            "status": "deleted",
            "space_id": "project-b",
            "files_total": 4,
            "files_deleted": 4,
            "access_grants_removed": 2,
        },
    ]
    calls = []
    successes = []

    class SuccessClient:
        async def call_tool(self, name, args):
            calls.append((name, args))
            return responses.pop(0)

    monkeypatch.setattr(shell, "show_success", successes.append)
    client = SuccessClient()
    await shell.dispatch(
        client,
        "space delete project-a --confirm --recover-access-grants",
        False,
    )
    await shell.dispatch(client, "space delete project-b --confirm", False)

    assert calls == [
        (
            "space_delete",
            {
                "space_id": "project-a",
                "confirm": True,
                "recover_access_grants": True,
            },
        ),
        (
            "space_delete",
            {"space_id": "project-b", "confirm": True},
        ),
    ]
    assert successes == [
        "Access grants cleaned (3 grants)",
        "Deleted (4 files, 2 grants)",
    ]


def test_space_delete_recovery_renderer_preserves_counts_keys_and_action(
    monkeypatch,
):
    stream = io.StringIO()
    monkeypatch.setattr(
        display,
        "console",
        display.Console(file=stream, color_system=None, width=240),
    )
    action = "Inspect [exact] prefix; do not retry & do not delete."
    failed_keys = ["project-a/live/a.md", "project-a/<unsafe>&.md"]

    display.show_space_delete_recovery(
        {
            "status": "partial",
            "space_id": "project-a",
            "recovery_required": True,
            "message": "payload deletion unconfirmed",
            "files_total": 7,
            "files_deleted": 3,
            "failed_keys": failed_keys,
            "marker_preserved": False,
            "access_grants_pending": 2,
            "recovery": {"retry_safe": False, "action": action},
        }
    )

    output = stream.getvalue()
    assert "Recovery Required (not successful)" in output
    assert "files_total: 7" in output
    assert "files_deleted: 3" in output
    assert "marker_preserved: false" in output
    assert "access_grants_pending: 2" in output
    assert "recovery.retry_safe: false" in output
    assert f"recovery.action: {action}" in output
    assert all(key in output for key in failed_keys)
    assert "Space deleted" not in output
