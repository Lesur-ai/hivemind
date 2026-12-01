# -*- coding: utf-8 -*-
"""Release-gate smoke-script lint.

The earlier ``scripts/release_smoke.sh`` shipped with three blocking bugs
that this lint guards against in CI:

1. ``HIVEMIND_BOOTSTRAP_TOKEN`` unset → script logged a warning and exited
   ``0`` (false-green). The fix-up fails closed with a clear error.
2. ``short_note`` was called with ``{"text": "..."}`` but the live
   ``live_note`` tool requires ``space_id`` + ``category`` + ``content``.
3. ``long_search`` was called but no such tool is registered on the live
   MCP surface (the long-tier tools are ``long_connect``, ``long_push``,
   ``long_status``, ``long_disconnect`` plus the historical ``long_query``).

This lint:

- ``bash -n``-validates the script (syntax check) and asserts the file is
  executable on the operator host's filesystem.
- Parses the ``mcp_call`` invocations via a focused regex and asserts every
  referenced tool is present in ``tests/fixtures/tool_surface.json`` (the
  P6-3 tool-surface lock).
- Asserts the script fails closed when ``HIVEMIND_BOOTSTRAP_TOKEN`` is
  unset (a textual check on the early ``if [ -z "${HIVEMIND_BOOTSTRAP_TOKEN:-}" ]
  then ... exit 1; fi`` block — the script must not exit 0 with a warning).
- Asserts the ``short_note`` call uses the required ``space_id``,
  ``category``, and ``content`` JSON keys.

Stdlib-only, offline, deterministic.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / "scripts" / "release_smoke.sh"
_SURFACE = _REPO_ROOT / "tests" / "fixtures" / "tool_surface.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _script_text() -> str:
    assert _SCRIPT.exists(), f"scripts/release_smoke.sh not found at {_SCRIPT}"
    return _SCRIPT.read_text(encoding="utf-8")


def _tool_surface_names() -> set[str]:
    """Flat set of tool names from the tool-surface fixture.

    The fixture stores a JSON object whose values include the registered
    tool names; we walk the JSON and collect every string value that looks
    like a ``<tier>_<verb>`` identifier so the lint is resilient to minor
    schema changes (e.g. ``aliases`` vs ``tools`` keys).
    """
    assert _SURFACE.exists(), f"tool surface fixture not found at {_SURFACE}"
    data = json.loads(_SURFACE.read_text(encoding="utf-8"))

    names: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(k, str) and re.fullmatch(r"[a-z]+_[a-z_]+", k):
                    names.add(k)
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            if re.fullmatch(r"[a-z]+_[a-z_]+", node):
                names.add(node)

    walk(data)
    return names


# Matches `mcp_call "<tool_name>" "<json args>"` invocations. The args
# string is a double-quoted shell literal whose JSON contents escape inner
# quotes as `\"`, so we accept either an escaped quote or any non-quote
# character up to the closing `"`.
_MCP_CALL_RE = re.compile(
    r'mcp_call\s+"(?P<tool>[a-z]+_[a-z_]+)"\s+"(?P<args>(?:\\.|[^"\\])*)"'
)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_script_passes_bash_syntax_check() -> None:
    """``bash -n scripts/release_smoke.sh`` must succeed."""
    if shutil.which("bash") is None:
        pytest.skip("bash not available on this host")
    result = subprocess.run(
        ["bash", "-n", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, (
        f"bash -n {_SCRIPT.name} failed (rc={result.returncode}):\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_script_is_executable() -> None:
    """The smoke script must be marked executable for the operator."""
    import os

    assert os.access(_SCRIPT, os.X_OK), (
        f"{_SCRIPT} must be executable (chmod +x). The release-gate smoke "
        "is operator-run; an unexecutable script means the operator has "
        "to remember to `bash` it explicitly, which is brittle."
    )


def test_script_fails_closed_when_bootstrap_token_unset() -> None:
    """The script MUST exit non-zero when HIVEMIND_BOOTSTRAP_TOKEN is unset.

    The earlier code path logged a warning and
    exited 0, producing a false-green. We assert the textual pattern of
    the fail-closed block — the script must:
      - test ``-z "${HIVEMIND_BOOTSTRAP_TOKEN:-}"`` (or equivalent)
      - emit a clear error
      - ``exit 1`` (NOT ``exit 0`` and NOT a bare ``return``)
    """
    text = _script_text()

    # The fail-closed guard must be present.
    assert re.search(
        r'if\s+\[\s+-z\s+"\$\{HIVEMIND_BOOTSTRAP_TOKEN:-\}"\s+\]\s*;\s*then',
        text,
    ), (
        "scripts/release_smoke.sh must contain a fail-closed guard of the "
        "form `if [ -z \"${HIVEMIND_BOOTSTRAP_TOKEN:-}\" ]; then ... exit "
        "1; fi`. The earlier `exit 0` path produced "
        "a false-green."
    )

    # And the guard must `exit 1` (not 0).
    # Find the guard block and check the first `exit N` after it.
    m = re.search(
        r'if\s+\[\s+-z\s+"\$\{HIVEMIND_BOOTSTRAP_TOKEN:-\}"\s+\]\s*;\s*then'
        r'(?P<body>.*?)\bfi\b',
        text,
        flags=re.DOTALL,
    )
    assert m is not None, "fail-closed guard block did not match expected shape"
    body = m.group("body")
    assert "exit 1" in body, (
        "fail-closed guard MUST `exit 1` when HIVEMIND_BOOTSTRAP_TOKEN is "
        "unset. Found body:\n" + body
    )
    assert "exit 0" not in body, (
        "fail-closed guard MUST NOT `exit 0` (that was the prior false-green)."
    )

    # And the failure message must point operators at a REAL remediation
    # path. The previously referenced
    # `scripts/bootstrap_admin_token.sh` helper does not exist in the repo;
    # the real mechanisms are the compose-injected ADMIN_BOOTSTRAP_KEY and
    # the admin_create_token MCP tool.
    assert re.search(
        r"ADMIN_BOOTSTRAP_KEY|admin_create_token", body
    ), (
        "fail-closed guard SHOULD point operators at a real remediation "
        "path (ADMIN_BOOTSTRAP_KEY from .env or admin_create_token)."
    )
    assert not re.search(r"bootstrap[_-]admin[_-]token", body, re.IGNORECASE), (
        "fail-closed guard must not reference the nonexistent "
        "scripts/bootstrap_admin_token.sh helper."
    )


def test_script_calls_only_registered_tools() -> None:
    """Every `mcp_call <tool>` must reference a tool in the surface fixture."""
    text = _script_text()
    surface = _tool_surface_names()

    calls = list(_MCP_CALL_RE.finditer(text))
    assert calls, (
        "No `mcp_call \"<tool>\" \"<args>\"` invocations found in "
        f"{_SCRIPT.name}. The smoke must exercise at least short_*, mid_* "
        "and long_*."
    )

    referenced_tools = {m.group("tool") for m in calls}
    unknown = referenced_tools - surface
    assert not unknown, (
        f"scripts/release_smoke.sh references unknown tool(s) "
        f"{sorted(unknown)} not present in tests/fixtures/tool_surface.json. "
        f"Surface tools available: {sorted(surface)}"
    )

    # Specifically: the script must exercise at least one short_*, mid_*
    # and long_* call (the three-tier round-trip required by ADR-0018
    # §Smoke).
    tiers = {t.split("_", 1)[0] for t in referenced_tools}
    for tier in ("short", "mid", "long"):
        assert tier in tiers, (
            f"scripts/release_smoke.sh must round-trip at least one "
            f"`{tier}_*` tool (ADR-0018 §Smoke). Referenced tools: "
            f"{sorted(referenced_tools)}"
        )


def test_short_note_call_uses_required_arguments() -> None:
    """`short_note` must pass `space_id`, `category`, and `content`.

    The earlier call used `{"text":"smoke note"}`
    which mismatches the live ``live_note`` signature (``space_id`` +
    ``category`` + ``content``).
    """
    text = _script_text()
    found = False
    for m in _MCP_CALL_RE.finditer(text):
        if m.group("tool") != "short_note":
            continue
        found = True
        args = m.group("args")
        for required_key in ("space_id", "category", "content"):
            assert f"\\\"{required_key}\\\"" in args or f'"{required_key}"' in args, (
                f"short_note invocation missing required JSON key "
                f"'{required_key}'. Found args: {args!r}"
            )
        # And it must NOT carry the obsolete `text` key.
        assert "\\\"text\\\"" not in args and '"text"' not in args, (
            f"short_note invocation still uses the obsolete 'text' key "
            f"(should be 'content'). Found args: {args!r}"
        )
    assert found, (
        "scripts/release_smoke.sh must include at least one "
        "`mcp_call \"short_note\" ...` invocation."
    )


def test_short_note_asserts_real_created_contract() -> None:
    """`short_note` success is `status == "created"`, never `"ok"` (P7-9).

    The real note-creation contract (``src/live_mem/core/live.py``) returns
    ``"created"``. Asserting ``!= "ok"`` would fail against a healthy
    stack, just as using incorrect ``space_create`` success statuses would.
    The smoke is operator-run; offline checks guard this contract as well.
    This anchor makes a regression to the wrong contract RED at lint time.
    """
    import re as _re

    text = _script_text()
    assert _re.search(
        r'^if \[ "\$short_status" != "created" \]; then$', text, _re.MULTILINE
    ), (
        "scripts/release_smoke.sh must assert the REAL short_note contract "
        '(`if [ "$short_status" != "created" ]; then`) — a successful '
        "short_note/live_note returns 'created', never 'ok'."
    )
    assert '"$short_status" != "ok"' not in text, (
        "scripts/release_smoke.sh still checks short_status against 'ok' — "
        "that is the wrong contract (P7-9 gap 1); the real success status "
        "is 'created'."
    )


def test_long_tier_call_is_a_registered_long_tool() -> None:
    """`long_search` does not exist.

    The script must call one of the registered long-tier tools — typically
    ``long_status`` (lightweight, accepts the disabled-state shape per
    ADR-0010 / P6-5).
    """
    text = _script_text()
    surface = _tool_surface_names()
    long_tools_called = [
        m.group("tool")
        for m in _MCP_CALL_RE.finditer(text)
        if m.group("tool").startswith("long_")
    ]
    assert long_tools_called, "No long_* invocation found in release_smoke.sh"
    for tool in long_tools_called:
        assert tool in surface, (
            f"release_smoke.sh calls long-tier tool {tool!r} which is NOT "
            f"in tests/fixtures/tool_surface.json. "
            f"`long_search` is the historical example; pick one of "
            f"{sorted(t for t in surface if t.startswith('long_'))}"
        )


def test_smoke_uses_external_s3_and_never_a_bundled_server() -> None:
    """#823: no dev profile, receipt-bound bucket cleanup, real restart readback.

    Static pins of the guards whose absence would turn the smoke into a pass
    without external storage evidence or let teardown touch foreign data. The
    live run itself is operator evidence (docs/testing/external-s3.md).
    """
    text = _script_text()
    live = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "--profile" not in live
    assert "minio:9000" not in live and "minio-init" not in live
    # Disposable mode: never replaces an operator .env, destroys by receipt only.
    assert "refuses to replace the existing .env" in live
    assert 's3_helper destroy --receipt "$RECEIPT"' in live
    assert "list-buckets" not in live and "delete-bucket" not in live
    # Operator mode: an external endpoint is required, the token still fails closed.
    assert 'fail ".env must set S3_ENDPOINT_URL' in live
    assert 'if [ -z "${HIVEMIND_BOOTSTRAP_TOKEN:-}" ]; then' in live
    # The resolved topology is checked for a packaged object store before `up`.
    build = live.index("docker compose build")
    initialize = live.index("docker compose run --rm --no-deps hivemind-operational-init")
    up = live.index("docker compose up -d --no-build")
    assert live.index("bundled object-storage server") < build < initialize < up
    assert live.index("STACK_STARTED=1") < initialize
    # Retained data survives a Core/Graph restart against the same bucket.
    restart = live.index("docker compose restart graph-memory hivemind")
    assert restart < live.index('mcp_call "short_read"') < live.index('mcp_call "long_push"')
    assert restart < live.index('mcp_call "mid_read"')


def test_smoke_object_store_filter_rejects_every_packaged_s3_server() -> None:
    """Execute the smoke's jq filter: a lexical pin missed a broken alternation."""
    import shutil
    import subprocess

    if shutil.which("jq") is None:
        pytest.skip("jq unavailable; the operator smoke requires it")
    text = _script_text()
    start = text.index("jq -e '[") + len("jq -e '")
    jq_filter = text[start:text.index("' >/dev/null; then", start)]

    def matches(image: str) -> bool:
        document = json.dumps({"services": {"svc": {"image": image}}})
        return subprocess.run(["jq", "-e", jq_filter], input=document, text=True,
                              capture_output=True).returncode == 0

    for image in ("minio/minio:RELEASE.2025-09-07T16-13-09Z", "quay.io/minio/minio:latest",
                  "docker.io/minio/mc:latest", "dxflrs/garage:v2.5.0", "docker.io/dxflrs/garage:v2.5.0", "dxflrs/garage",
                  "chrislusf/seaweedfs",
                  "chrislusf/seaweedfs:4.51", "rustfs/rustfs:1.0.4", "localstack/localstack:4"):
        assert matches(image), image
    for image in ("neo4j:5.26.28-community", "qdrant/qdrant:v1.16.2", "hivemind:latest",
                  "hivemind-graph-memory:latest", "example/minio-client-docs:1"):
        assert not matches(image), image


# ---------------------------------------------------------------------------
# Step 5a behaviour: async long_push admission and job follow-up (#1472)
# ---------------------------------------------------------------------------
#
# The textual guards above cannot tell whether a "queued" long_push is
# followed to completion. These cases source the marked helper block from the
# real script and run it under bash with a stubbed mcp_call, so each verdict is
# exercised against the actual shell code. `date` and `sleep` are replaced by a
# fake clock, which keeps the timeout case instant and deterministic.

_HELPERS_RE = re.compile(
    r"^# BEGIN long-push-verification\n(?P<body>.*?)^# END long-push-verification$",
    re.MULTILINE | re.DOTALL,
)

_HARNESS = r'''
set -euo pipefail
log() { printf '[release-smoke] %s\n' "$*"; }
fail() { printf '[release-smoke][FAIL] %s\n' "$*" >&2; printf 'failed-at=%s\n' "$(date)" >&2; exit 1; }
# The fake clock lives in a file because mcp_call runs in a command-substitution
# subshell: a slow response must move the time the caller observes.
date() { cat "$CLOCK"; }
sleep() { printf '%s\n' "$(( $(cat "$CLOCK") + $1 ))" > "$CLOCK"; }
# Each job has a file of "<seconds> <json>" lines, one per poll; the last line
# repeats. The seconds advance the clock, modelling a slow or stalled request.
mcp_call() {
  printf '%s max_time=%s %s\n' "$1" "${MCP_CALL_MAX_TIME:-unset}" "$2" >> "$CALLS"
  local job file line
  job=$(printf '%s' "$2" | jq -r '.job_id')
  file="$RESP_DIR/$job"
  [ -f "$file" ] || { printf '{"status":"not_found"}'; return 0; }
  line=$(head -n 1 "$file")
  if [ "$(wc -l < "$file")" -gt 1 ]; then
    tail -n +2 "$file" > "$file.next" && mv "$file.next" "$file"
  fi
  sleep "${line%% *}"
  printf '%s' "${line#* }"
}
'''


def _queued(*job_ids: object, errors: object = 0) -> dict:
    return {
        "status": "queued",
        "errors": errors,
        "pushed": 0,
        "items": [{"index": i, "job_id": j, "status": "queued"} for i, j in enumerate(job_ids)],
    }


def _run_verify_long_push(
    tmp_path: Path,
    response: dict,
    jobs: dict[str, list],
    *,
    timeout: int = 60,
    poll: int = 5,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run verify_long_push; a job step is a status or a (status, delay) pair."""
    for bin_name in ("bash", "jq"):
        if shutil.which(bin_name) is None:
            pytest.skip(f"{bin_name} not available on this host")
    match = _HELPERS_RE.search(_script_text())
    assert match, "release_smoke.sh must keep the long-push-verification marker block"
    resp_dir = tmp_path / "jobs"
    resp_dir.mkdir()
    for job_id, steps in jobs.items():
        lines = []
        for step in steps:
            status, delay = step if isinstance(step, tuple) else (step, 0)
            lines.append(f"{delay} {json.dumps({'status': status, 'job_id': job_id})}\n")
        (resp_dir / job_id).write_text("".join(lines), encoding="utf-8")
    calls = tmp_path / "calls.log"
    calls.touch()
    clock = tmp_path / "clock"
    clock.write_text("1000\n", encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        _HARNESS + match.group("body") + '\nverify_long_push "smoke-test" "$PUSH_RESPONSE"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", str(driver)],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
             "PUSH_RESPONSE": json.dumps(response), "RESP_DIR": str(resp_dir),
             "CALLS": str(calls), "CLOCK": str(clock),
             "LONG_JOB_TIMEOUT_SECONDS": str(timeout), "LONG_JOB_POLL_SECONDS": str(poll)},
    )
    return result, calls.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("response", "jobs", "expected_polls"),
    [
        (_queued("job-a"), {"job-a": ["succeeded"]}, 1),
        (_queued("job-a", "job-b"),
         {"job-a": ["queued", "running", "succeeded"], "job-b": ["running", "succeeded"]}, 5),
        # A dedup outcome is tolerated as long as another job really ingested.
        (_queued("job-a", "job-b"), {"job-a": ["succeeded"], "job-b": ["skipped"]}, 2),
        # Synchronous push of a space without ontology_setup: nothing to follow.
        ({"status": "ok", "pushed": 1, "errors": 0}, {}, 0),
    ],
    ids=["one-job", "polled-to-success", "skip-plus-success", "sync-ok"],
)
def test_long_push_passes_only_after_jobs_succeed(
    tmp_path: Path, response: dict, jobs: dict[str, list[str]], expected_polls: int
) -> None:
    result, calls = _run_verify_long_push(tmp_path, response, jobs)
    assert result.returncode == 0, result.stderr
    assert len(calls) == expected_polls, calls
    assert all(c.startswith("long_ingest_status ") for c in calls), calls
    # Every status request is capped by the remaining batch budget (60 s).
    for call in calls:
        max_time = re.search(r"max_time=(\S+)", call).group(1)
        assert max_time.isdigit() and 0 < int(max_time) <= 60, call


@pytest.mark.parametrize(
    ("response", "jobs", "message"),
    [
        # Admission shape (AC1).
        (_queued("job-a", errors=1), {"job-a": ["succeeded"]}, "errors == 0"),
        (_queued("job-a", errors="0"), {"job-a": ["succeeded"]}, "errors == 0"),
        (_queued(), {}, "at least one item"),
        (_queued(None), {}, "at least one item"),
        (_queued('job"x'), {}, "at least one item"),
        ({"status": "queued", "errors": 0}, {}, "at least one item"),
        ({"status": "ok", "pushed": 0, "errors": 0}, {}, "pushed >= 1"),
        ({"status": "ok", "pushed": 1, "errors": 1}, {}, "errors == 0"),
        ({"status": "error", "message": "boom"}, {}, "status='error'"),
        ({}, {}, "status='missing'"),
        # Job outcomes (AC2).
        (_queued("job-a", "job-b"), {"job-a": ["succeeded"], "job-b": ["running", "failed"]},
         "job-b ended in status='failed'"),
        (_queued("job-a"), {"job-a": ["cancelled"]}, "status='cancelled'"),
        (_queued("job-a"), {"job-a": ["held"]}, "status='held'"),
        (_queued("job-a"), {"job-a": ["error"]}, "status='error'"),
        (_queued("job-a"), {}, "status='not_found'"),
        (_queued("job-a"), {"job-a": ["skipped"]}, "no admitted ingestion job reached succeeded"),
        (_queued("job-a"), {"job-a": ["running"]}, "still pending after 60s: job-a"),
        # Deadline enforcement across requests and sleeps (#1476 R1).
        (_queued("job-a"), {"job-a": [("succeeded", 61)]}, "arrived after the 60s deadline"),
        (_queued("job-a", "job-b"), {"job-a": [("running", 60)], "job-b": ["succeeded"]},
         "still pending after 60s: job-a job-b"),
    ],
    ids=[
        "errors-nonzero", "errors-not-number", "items-empty", "job-id-missing",
        "job-id-unsafe", "items-absent", "sync-pushed-zero", "sync-errors",
        "push-error", "push-no-status", "job-failed", "job-cancelled", "job-held",
        "job-error", "job-not-found", "no-success", "timeout",
        "success-after-deadline", "stalled-request-exhausts-budget",
    ],
)
def test_long_push_fails_closed(
    tmp_path: Path, response: dict, jobs: dict[str, list[str]], message: str
) -> None:
    result, _calls = _run_verify_long_push(tmp_path, response, jobs)
    assert result.returncode != 0, result.stdout
    assert "[release-smoke][FAIL]" in result.stderr
    assert message in result.stderr, result.stderr


def test_long_push_sleep_never_overruns_the_deadline(tmp_path: Path) -> None:
    """A poll interval longer than the budget must not let a late success pass.

    Reviewer reproduction (#1476 R1): timeout=1 and poll=10 used to sleep the
    full 10 s and then accept the next success.
    """
    result, calls = _run_verify_long_push(
        tmp_path, _queued("job-a"), {"job-a": ["running", "succeeded"]}, timeout=1, poll=10
    )
    assert result.returncode != 0, result.stdout
    assert "still pending after 1s: job-a" in result.stderr, result.stderr
    assert len(calls) == 1, calls
    # The verdict lands at the deadline (clock starts at 1000), not a full
    # poll interval later.
    assert "failed-at=1001" in result.stderr, result.stderr


def test_long_push_step_uses_the_tested_verdict() -> None:
    """Step 5a must route the real long_push response through verify_long_push."""
    text = _script_text()
    helpers = _HELPERS_RE.search(text)
    assert helpers, "release_smoke.sh must keep the long-push-verification marker block"
    main_flow = text[helpers.end():]
    assert re.search(
        r'^long_push_response=\$\(mcp_call "long_push" .*\)\nverify_long_push "\$SMOKE_SPACE_ID" "\$long_push_response"$',
        main_flow,
        re.MULTILINE,
    ), "step 5a must call verify_long_push on the long_push response"


# ---------------------------------------------------------------------------
# Cleanup behaviour: bucket destruction and .env ownership (#823 review R1)
# ---------------------------------------------------------------------------
#
# The marked cleanup block is sourced from the real script and run under bash
# with stubbed docker and s3_helper, so each verdict exercises the shell code
# that a smoke run executes on exit.

_CLEANUP_RE = re.compile(
    r"^# BEGIN smoke-cleanup\n(?P<body>.*?)^# END smoke-cleanup$",
    re.MULTILINE | re.DOTALL,
)

_CLEANUP_HARNESS = r'''
log() { printf '[release-smoke] %s\n' "$*"; }
docker() {
  printf 'docker %s\n' "$*" >> "$CALLS"
  case "$2" in
    down) return "$DOWN_RC" ;;
    ps) [ "$PS_RC" -eq 0 ] || return "$PS_RC"; printf '%s' "$PS_OUT" ;;
  esac
}
s3_helper() { printf 's3_helper %s\n' "$*" >> "$CALLS"; return 0; }
'''


def _run_cleanup(tmp_path: Path, *, stack_started: int = 1, down_rc: int = 0, ps_rc: int = 0,
                 ps_out: str = "", own_env: bool = True, exit_code: int = 0):
    if shutil.which("bash") is None:
        pytest.skip("bash not available on this host")
    match = _CLEANUP_RE.search(_script_text())
    assert match, "release_smoke.sh must keep the smoke-cleanup marker block"
    work = tmp_path / "repo"
    run_dir = tmp_path / "run"
    work.mkdir()
    run_dir.mkdir()
    receipt = run_dir / "bucket-receipt.json"
    receipt.write_text("{}", encoding="utf-8")
    env_file = work / ".env"
    env_file.write_text("S3_BUCKET_NAME=x\n", encoding="utf-8")
    owned_inode = str(env_file.stat().st_ino) if own_env else "0"
    calls = tmp_path / "calls.log"
    calls.touch()
    driver = tmp_path / "driver.sh"
    driver.write_text(
        _CLEANUP_HARNESS + match.group("body")
        + "\ntrap cleanup EXIT\nexit \"$EXIT_CODE\"\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", str(driver)], cwd=work, capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "CALLS": str(calls),
             "DOWN_RC": str(down_rc), "PS_RC": str(ps_rc), "PS_OUT": ps_out,
             "EXIT_CODE": str(exit_code), "STACK_STARTED": str(stack_started),
             "RECEIPT": str(receipt), "RUN_DIR": str(run_dir), "OWNED_ENV_INODE": owned_inode},
    )
    return result, calls.read_text(encoding="utf-8").splitlines(), env_file, run_dir


@pytest.mark.parametrize(
    ("down_rc", "ps_rc", "ps_out"),
    [(1, 0, ""), (0, 1, ""), (0, 0, "c0ffee\n")],
    ids=["down-failed", "ps-failed", "containers-remain"],
)
def test_cleanup_keeps_bucket_until_the_stack_is_proven_down(tmp_path, down_rc, ps_rc, ps_out):
    result, calls, env_file, run_dir = _run_cleanup(tmp_path, down_rc=down_rc, ps_rc=ps_rc, ps_out=ps_out)
    assert result.returncode != 0
    assert not any(call.startswith("s3_helper destroy") for call in calls), calls
    # Recovery inputs survive: the receipt and the .env that `down -v` needs.
    assert env_file.exists() and (run_dir / "bucket-receipt.json").exists()
    assert "NOT proven down" in result.stdout


def test_cleanup_destroys_the_receipt_bucket_after_proven_teardown(tmp_path):
    result, calls, env_file, run_dir = _run_cleanup(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["docker compose down -v", "docker compose ps -a -q",
                     f"s3_helper destroy --receipt {run_dir / 'bucket-receipt.json'}"]
    assert not env_file.exists() and not run_dir.exists()


def test_cleanup_never_removes_a_env_it_did_not_create(tmp_path):
    result, calls, env_file, _ = _run_cleanup(tmp_path, own_env=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert env_file.read_text(encoding="utf-8") == "S3_BUCKET_NAME=x\n"
    assert any(call.startswith("s3_helper destroy") for call in calls)


def test_cleanup_before_compose_up_needs_no_teardown(tmp_path):
    result, calls, env_file, _ = _run_cleanup(tmp_path, stack_started=0, exit_code=3)
    assert result.returncode == 3
    assert not any(call.startswith("docker") for call in calls)
    assert any(call.startswith("s3_helper destroy") for call in calls)
    assert not env_file.exists()


def test_env_ownership_is_taken_only_after_exclusive_render():
    """The inode is recorded after render-env succeeds, never before it runs."""
    text = _script_text()
    render = text.index("s3_helper render-env")
    assert text.index('OWNED_ENV_INODE="$(file_inode .env)"') > render
    assert "OWNED_ENV=1" not in text
