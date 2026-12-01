# -*- coding: utf-8 -*-
"""Source guards for the blocking issue #183 Docker runtime proof.

The behavior itself runs on the Linux Docker runner. These tests make removal or
weakening of that runtime job visible in the ordinary Python test job.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _read(relative: str) -> str:
    path = ROOT / relative
    if not path.exists():
        # The private CI workflow is excluded from the public release tree; this
        # lint targets the private repo and skips when its subject is absent.
        pytest.skip(f"{relative} is private-only (absent from the public release tree)")
    return path.read_text(encoding="utf-8")


# Excluded from the public export, so either one identifies the private tree
# (the overlay source is the marker test_p13_consumer_migration already uses).
_PRIVATE_TREE_MARKERS = (
    ".github/workflows/build.yml",
    "release/public-overlay/.github/workflows/ci.yml",
)


def _read_private_ci() -> str:
    # #1074: the public tree also has a .github/workflows/ci.yml, the public
    # overlay, so the file's existence cannot select the private oracle. Skip
    # only outside the private tree; inside it a missing ci.yml fails.
    if not any((ROOT / marker).is_file() for marker in _PRIVATE_TREE_MARKERS):
        pytest.skip("the private CI workflow is absent from the public release tree")
    return (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def _build_job_body(workflow: str) -> str:
    match = re.search(
        r"(?ms)^  build:\n(?P<body>.*?)(?=^  [A-Za-z_][A-Za-z0-9_]*:|\Z)", workflow
    )
    assert match is not None, "missing workflow job 'build'"
    return match.group("body")


def _assert_ci_gate(workflow: str) -> None:
    assert "  embedded_secret_runtime:" in workflow
    assert "run: bash scripts/verify_embedded_secret_docker.sh" in workflow
    # embedded_secret_runtime must be a REQUIRED build dependency (issue #183),
    # regardless of any other required jobs (e.g. the P9-3 public_tree gate) also
    # being listed in the same `needs:`. Scoped to the build job's own body: a
    # different job's needs: line can also legitimately mention
    # embedded_secret_runtime (TQ-8's aggregate Required CI gate does), which
    # would otherwise mask this job's own dependency being dropped.
    build_body = _build_job_body(workflow)
    needs_lines = [ln for ln in build_body.splitlines() if ln.strip().startswith("needs:")]
    assert any("embedded_secret_runtime" in ln for ln in needs_lines), (
        "embedded_secret_runtime must be listed in the build job's needs"
    )


def _assert_proof_matrix(shell: str, helper: str) -> None:
    for marker in (
        "PROOF_QUIESCENCE_OK",
        "root_owned_entries",
        "PROOF_INIT_CONTENTS_OK",
        "PROOF_RECREATE_OK",
        "PROOF_MESH_LOCK_CREATED",
        "PROOF_MESH_LOCK_RESTART_OK",
        "PROOF_INIT_REJECTED kind=$suffix",
        "PROOF_REJECTED_ENTRY_RETAINED",
        "PROOF_CAP_CHOWN_REQUIRED",
        "PROOF_UNSUPPORTED_FILESYSTEM_REJECTED",
        "PROOF_ISSUE_183_DOCKER_OK",
    ):
        assert marker in shell or marker in helper
    for command in (
        "main-write",
        "main-read",
        "mesh-lock-create",
        "mesh-lock-reacquire",
        "inspect-initialized",
        "legacy-wait",
        "expect-entry",
    ):
        assert command in shell
        assert command in helper
    for runtime_assertion in (
        'int(_status_value("CapEff"), 16)',
        '_status_value("NoNewPrivs")',
        'os.statvfs("/").f_flag & os.ST_RDONLY',
        'Path("/proc/net/dev")',
        "initialize_volume()",
        "resolve_embedded_token(generate=generate)",
        "hashlib.sha256",
        "MeshProcessIdentityLock(",
        "_assert_main_profile()",
        'entry.read_bytes() == (stem + "\\n").encode("ascii")',
        "stat.S_IMODE(directory_info.st_mode) == 0o700",
        "stat.S_IMODE(info.st_mode) == 0o600",
    ):
        assert runtime_assertion in helper

    # #2740: the product image no longer ships the helper. The proof layers it
    # onto its own freshly built image before the first container runs it.
    build_position = shell.index('compose_for "$PRIMARY_PROJECT" build hivemind-secrets-init')
    copy_position = shell.index(
        'docker cp "$REPO_ROOT/scripts/verify_embedded_secret_container.py"', build_position
    )
    commit_position = shell.index(
        'docker commit "$HELPER_CONTAINER" "$HIVEMIND_PROOF_IMAGE"', copy_position
    )
    first_use_position = shell.index('seed_volume "$PRIMARY_PROJECT"', build_position)
    assert build_position < copy_position < commit_position < first_use_position

    create_position = shell.index("mesh-lock-create")
    initializer_position = shell.index("PRODUCTION_INIT_NAME=", create_position)
    reacquire_position = shell.index("mesh-lock-reacquire", initializer_position)
    assert create_position < initializer_position < reacquire_position
    for exact_profile in (
        'compose_for "$PRIMARY_PROJECT" run --rm --no-deps -T \\\n'
        '  --name "$MESH_CREATE_NAME" hivemind',
        'compose_for "$PRIMARY_PROJECT" run --rm --no-deps -T \\\n'
        '  --name "$PRODUCTION_INIT_NAME" hivemind-secrets-init',
        'compose_for "$PRIMARY_PROJECT" run --rm --no-deps -T \\\n'
        '  --name "$MESH_REACQUIRE_NAME" hivemind',
    ):
        assert exact_profile in shell

    helper_position = helper.index("def _mesh_process_lock(")
    main_profile_position = helper.index(
        "uid, gid = _assert_main_profile()", helper_position
    )
    pre_reacquire_validation = helper.index(
        "_assert_mesh_process_lock(uid=uid, gid=gid)", main_profile_position
    )
    real_lock_position = helper.index(
        "lock = MeshProcessIdentityLock(", pre_reacquire_validation
    )
    assert (
        helper_position
        < main_profile_position
        < pre_reacquire_validation
        < real_lock_position
    )


def test_issue_183_docker_proof_is_blocking_and_complete() -> None:
    # #991: the Private CI jobs live in ci.yml, which build.yml calls.
    _assert_ci_gate(_read_private_ci())
    _assert_proof_matrix(
        _read("scripts/verify_embedded_secret_docker.sh"),
        _read("scripts/verify_embedded_secret_container.py"),
    )


def test_mutation_red_runtime_job_removed_from_build_dependencies() -> None:
    original = _read_private_ci()
    _assert_ci_gate(original)
    build = _build_job_body(original)
    mutated_build = re.sub(r"(?m)^(    needs: \[.*)embedded_secret_runtime, ", r"\1", build)
    assert mutated_build != build, "build dependency mutation must apply"
    workflow = original.replace(build, mutated_build, 1)
    assert workflow != original, "mutation target string no longer matches ci.yml"
    with pytest.raises(AssertionError):
        _assert_ci_gate(workflow)


def test_mutation_red_persistence_recreate_proof_removed() -> None:
    shell = _read("scripts/verify_embedded_secret_docker.sh").replace(
        "PROOF_RECREATE_OK", "PROOF_RECREATE_REMOVED"
    )
    with pytest.raises(AssertionError):
        _assert_proof_matrix(
            shell,
            _read("scripts/verify_embedded_secret_container.py"),
        )


def test_mutation_red_proof_helper_not_layered() -> None:
    shell = _read("scripts/verify_embedded_secret_docker.sh")
    start = shell.index('docker cp "$REPO_ROOT/scripts/verify_embedded_secret_container.py"')
    end = shell.index("\n", shell.index("/app/scripts/verify_embedded_secret_container.py", start))
    shell = shell[:start] + shell[end + 1:]
    with pytest.raises((AssertionError, ValueError)):
        _assert_proof_matrix(
            shell,
            _read("scripts/verify_embedded_secret_container.py"),
        )


def test_mutation_red_mesh_restart_initializer_removed() -> None:
    shell = _read("scripts/verify_embedded_secret_docker.sh")
    start = shell.index("PRODUCTION_INIT_NAME=")
    end = shell.index("# Back under the exact main profile", start)
    shell = shell[:start] + shell[end:]
    with pytest.raises((AssertionError, ValueError)):
        _assert_proof_matrix(
            shell,
            _read("scripts/verify_embedded_secret_container.py"),
        )
