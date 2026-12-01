# Testing Hivemind

This guide covers the tests shipped in a public Hivemind source snapshot and
the checks run by [Public CI](../.github/workflows/ci.yml). Use an isolated
development environment; the nominal Python suite needs no production
credentials or live provider account.

## Install and run the public checks

Python 3.14, `uv`, and Node.js 24 are required for the complete
nominal suite, including its dependency-free browser-script harnesses.

```bash
uv sync --locked --dev
uv run --no-sync pytest tests/ -q --strict-markers --durations=50
uv run python scripts/check_doc_links.py
git diff --check
```

Tests that start Core provision its operational store under pytest's
temporary directory, and the store refuses non-durable filesystems by design
(see [the operational store](OPERATIONAL_STORE.md)). Where `/tmp` is tmpfs or
overlay, as on several Linux distributions and in containers, point `TMPDIR`
at a directory on ext4, XFS, btrfs or ZFS (APFS or HFS on macOS), for example
`TMPDIR="$HOME/.cache/hivemind-tmp" uv run --no-sync pytest tests/`. The
Claude Code plugin's checkpoint store also refuses a directory whose parents
another user can write (except sticky ones such as `/tmp`), so keep that
directory's parents private to you or root. CI shard runs prefer such a
directory and fail with one explicit error when no durable one is available;
when every durable candidate has a shared parent, they keep the first one and
print a warning naming that parent, so only the plugin checkpoint cases fail.

Public CI maintains one complete Python 3.14.8 suite, running ten disjoint
shards on X64, followed by complete-evidence and documentation checks. Each
PR/main job is limited to twenty minutes. It does not build container images, run
paid provider certification, or publish packages. Release image validation is
a separate maintainer step; container publication uses the tag-gated
[release workflow](../.github/workflows/release.yml).

Passing a focused selection is useful evidence for a change, not a substitute
for the complete applicable checks. Report the exact command, runtime, result,
and any skips when contributing.

## Pytest taxonomy

Every collected Python test receives exactly one primary marker from its
repository path. The ordered rules live in
[`tests/test_quality_policy.py`](../tests/test_quality_policy.py) and the marker
declarations live in [`pyproject.toml`](../pyproject.toml).

| Marker | Meaning | Example command |
| --- | --- | --- |
| `unit` | Isolated behavior without a dedicated runtime dependency | `uv run pytest -m unit -q` |
| `integration` | Cross-component, subprocess, runtime, Docker, or smoke behavior | `uv run pytest -m integration -q` |
| `contract` | Documentation, policy, workflow, and public-surface contracts | `uv run pytest -m contract -q` |
| `security_protocol` | Authorization, recovery, routing, and fail-closed protocol safety | `uv run pytest -m security_protocol -q` |
| `e2e` | Collected Python end-to-end scenarios | `uv run pytest -m e2e -q` |

The orthogonal `slow` and `optional` markers do not replace a primary marker:

- `slow` selects exhaustive opt-in exploration. Run the current property suite
  with `HIVEMIND_PROPERTY_SLOW=1 uv run pytest -m slow -q`.
- `optional` identifies a proof requiring an external binary or service.
  Discover it with `uv run pytest -m optional --collect-only -q`, then inspect
  each test's prerequisites before executing it. Current optional proofs use
  `HIVEMIND_TEST_CADDY_BIN` and `HIVEMIND_QDRANT_TEST_URL`; point them only at
  resources dedicated to testing.

The default `uv run pytest tests/` remains the complete nominal Python suite.
An environment-dependent skip is a recorded limitation, not evidence that the
skipped behavior passed.

## CI execution environments

PR and main CI run the complete X64 suite. Native ARM64 validation is reserved
for final release assembly, including the exact public tree before publication.
Architecture checks must run natively, and an unavailable runner must not
weaken the test scope or the required result. The historical required context
`Test public tree (Python 3.14.8, arm64)` is an X64 compatibility verdict; its
name remains stable for branch protection and is not an ARM64 release proof.

Private engineering CI uses one complete branch-coverage run as its Python
correctness reference, plus explicit uninstrumented timing and cancellation
sentinels on two workers. The sentinel policy names test definitions with a
reason; collection resolves every parameter variant on the tested source.
Missing definitions, skipped sentinels and incomplete worker evidence fail the
gate. `Tests` requires both the plain verdict and the complete coverage floors.
The staged public tree retains its separate complete uninstrumented suite.

Maintainers can dispatch private CI with `plain_scope=complete` to retain a
complete plain comparison on ten workers. That run also executes the sentinels
against the same source SHA and records separate qualification evidence.
Collection/source/policy digests keep the scopes distinct; sentinel coverage
cannot satisfy the complete branch-coverage gate. Neither the critical floors
nor the current twenty-eight-minute (1680 s) test-process budget changes as part of this
simplification; the budget comes from the separate maintainer update.

AUTH rotation sentinels (`RotationWaits` in
[`tests/test_auth_native_rotation.py`](../tests/test_auth_native_rotation.py))
bound each awaited stage to 10 s and the scenario body to 30 s (60 s and 90 s
under coverage). These are test liveness bounds, not product response-time
contracts. `HIVEMIND_TEST_HOST_FACTOR` multiplies them on slow hosts: a number
from 1 to 10, read once per process, 1 when unset. Any other value, including
an empty string, fails the test that reads it. Diagnostics print
`host_factor=X` when X is not 1. Phase, state, fence and ticket assertions do
not change. Private CI sets the factor for its test shard jobs.

## Dedicated and manual runners

These suites are separate from nominal pytest discovery. Their entry points
are listed in `DEDICATED_SUITES` inside
[`tests/test_quality_policy.py`](../tests/test_quality_policy.py).

| Suite | What it verifies | How to start |
| --- | --- | --- |
| Playwright E2E | The shipped admin UI with controlled API responses | Install and run as shown below |
| Embedded-credential Docker integration | Credential-volume handling in real containers | `bash scripts/verify_embedded_secret_docker.sh` |
| Manual server recipe | Selected operations against an explicitly configured test stack | `uv run python scripts/test_recette.py --list` |
| Async-ingestion demonstrator | A live example, with limitations described in the [CLI guide](../scripts/README.md#async-ingestion-demonstrator--test_async_ingest_e2epy) | `uv run python scripts/test_async_ingest_e2e.py --help` |

Playwright uses Chromium and serves the real static bundle with controlled
network responses; it does not need a running Hivemind deployment:

```bash
cd tests/e2e
npm ci
npx playwright install chromium
npx playwright test --list
npx playwright test
```

On Linux, Chromium may also require operating-system packages. Install the
browser's prerequisites in your disposable test environment. Keep the browser
sandbox enabled for ordinary local runs.

The Docker proof needs Docker and builds isolated test images/containers. The
manual server scripts can write or delete test data and spend provider budget:
read the [CLI and manual-test guide](../scripts/README.md), use a disposable
stack and dedicated credentials, and select the intended suite explicitly.
Never run them against an existing customer space. The async demonstrator's
success banner is not proof of rollback, cleanup, or complete data integrity.

`pyproject.toml` restricts pytest discovery to `tests/`. A new
`scripts/test_*.py` file must be registered in the dedicated/manual suite
manifest or tooling allowlist; otherwise the taxonomy contract fails. Do not
wrap an entire manual or dedicated runner inside a collected pytest test.

## One active runner per process tree

The nominal suite and guarded dedicated runners use
`HIVEMIND_ACTIVE_TEST_RUNNER` to prevent accidentally launching complete
nested suites. Full nested pytest selection, unrelated Playwright processes,
the embedded-credential Docker proof, and the manual server recipe refuse
nested execution. Playwright admits only its owning process and direct workers.
A focused nested pytest file or node ID remains available for process-isolation
tests.

- Refused below a guarded runner: `pytest`, `pytest tests/`,
  `npx playwright test`, `bash scripts/verify_embedded_secret_docker.sh`,
  and `python scripts/test_recette.py`.
- Permitted for a focused process-isolation proof: `pytest tests/test_config.py`
  or one `file.py::nodeid`.

The async-ingestion demonstrator does not currently enforce this runner guard.
Do not launch it from another test runner. A process-tree guard does not
coordinate independent shells or protect a live service from test traffic.

## Regression and mutation evidence

For a behavior change, add a focused regression that fails without the fix and
passes with it. Where feasible, prove a safety guard by removing or weakening
the guarded input or branch and showing that the test fails. Do not delete
cases, lower expectations, or count skipped cases as successful proofs.

For example, the shipped alias-registration guard exercises missing sources,
existing canonical names, collisions, and missing callables:

```bash
uv run pytest tests/test_mcp_tool_surface.py::test_alias_registration_fails_closed -q
```

A new parameter row should exercise a distinct branch, protocol state, input
class, platform contract, failure message, or mutation. Give rows stable,
descriptive IDs. Avoid multiplying examples that reach the same branch and
assertion.

Use `--durations=50` and repeat comparable runs in the same environment when
investigating regressions. Timings from different machines or provider-backed
runs are not interchangeable, and this snapshot makes no portable runtime or
coverage-percentage promise.

Public duration profiles are scheduling estimates, not runtime qualification.
The exported retention test modules currently have no measured module weights
in the public profile and may use the planner's 0.1-second plain default.
Their runtime within the 1680-second process and 40-minute shard job limits remains a
release-gate blocker until complete public qualification succeeds on the exact
final public source. Private CI success does not clear this public release gate.
Complete scope, evidence checks and coverage requirements remain mandatory.
