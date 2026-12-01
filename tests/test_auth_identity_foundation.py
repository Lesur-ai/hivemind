"""Inactive identity values: AUTH0 input semantics, never runtime authority."""

from dataclasses import FrozenInstanceError
from copy import deepcopy
import pytest

from hivemind_identity import (
    EmailPolicy, IdentityValidationError, IdentitySet, NormalizedEmail,
    normalize_email, parse_identity_set,
)

USER = "bd9bb330-3e99-4cf0-b27e-1e96bd46e812"
AGENT = "4707d03e-3db7-466c-a4be-2b530fc14c09"
SERVICE = "dd513b0d-8af7-4d93-bac8-6a99cba49de8"
DOMAIN = "2306b2d2-e876-4e2c-8945-6c5433bfce29"
OTHER = "fd7f5a59-364d-491c-a3c5-d83d4296b319"


def bundle(association="none"):
    target = {"none": None, "user": USER, "service_account": SERVICE}[association]
    return {
        "users": [{"user_id": USER, "status": "active", "revision": 1}],
        "service_accounts": [{"service_account_id": SERVICE, "status": "active", "revision": 1}],
        "agents": [{
            "agent_id": AGENT, "status": "active", "revision": 1,
            "authority_mode": "auth17", "association_kind": association,
            "associated_principal_id": target, "association_revision": 0,
        }],
        "member_references": [
            {"member_kind": "user", "member_id": USER},
            {"member_kind": "agent", "member_id": AGENT},
        ],
    }


@pytest.mark.parametrize("display,canonical", [
    (" Alice+lab@EXAMPLE.org \t\r\n", "alice+lab@example.org"),  # ADR-0038 folds case
    ("alice+lab@example.org", "alice+lab@example.org"),
    ("a.b@example.org", "a.b@example.org"),
    ("ab@example.org", "ab@example.org"),
    ("x@bücher.example", "x@xn--bcher-kva.example"),
    ("x@xn--bcher-kva.example", "x@xn--bcher-kva.example"),
    ("x@faß.example", "x@xn--fa-hia.example"),
    ("x@fass.example", "x@fass.example"),
    ("o'neil!%+-_@example.org", "o'neil!%+-_@example.org"),
])
def test_email_contract(display, canonical):
    value = normalize_email(display, EmailPolicy(DOMAIN))
    assert value.display == display
    assert value.key == (DOMAIN, 1, canonical)
    with pytest.raises(FrozenInstanceError):
        value.display = "changed"


def test_ascii_case_folds_in_every_policy_version():
    # ADR-0038 supersedes the version-1 case-preserving freeze: both versions
    # compare case-insensitively; version 2 keeps its validation only.
    assert normalize_email("Alice@EXAMPLE.org", EmailPolicy(DOMAIN)).key == (DOMAIN, 1, "alice@example.org")
    policy = EmailPolicy(DOMAIN, version=2, provider_guarantee="Configured provider documented guarantee")
    assert normalize_email("Alice+X@EXAMPLE.org", policy).key == (DOMAIN, 2, "alice+x@example.org")
    for bad in (True, 1.0, "1", 0, 3):
        with pytest.raises(IdentityValidationError):
            EmailPolicy(DOMAIN, version=bad)
    with pytest.raises(IdentityValidationError):
        EmailPolicy(DOMAIN, version=2)
    with pytest.raises(IdentityValidationError):
        EmailPolicy(DOMAIN, provider_guarantee="Cannot silently fold v1")


def test_email_equality_and_hash_use_only_the_comparison_key():
    policy = EmailPolicy(DOMAIN)
    first = normalize_email(" Alice@BÜCHER.example \t", policy)
    second = normalize_email("Alice@xn--bcher-kva.example", policy)
    assert first.display != second.display
    assert first == second
    assert hash(first) == hash(second)
    assert len({first, second}) == 1
    assert first == normalize_email("alice@bücher.example", policy)
    assert first != normalize_email("Alice@bücher.example", EmailPolicy(OTHER))
    folded = EmailPolicy(DOMAIN, 2, "Configured provider documented guarantee")
    assert normalize_email("Alice@example.org", folded) == normalize_email("alice@EXAMPLE.org", folded)
    assert normalize_email("alice@example.org", folded) != normalize_email("alice@example.org", policy)


def test_email_row_selection_folds_legacy_keys_and_refuses_ambiguity():
    # ADR-0038: stores may hold keys written under the former case-preserving
    # rule. They match case-insensitively; two live accounts never resolve.
    from hivemind_identity.email import fold_email_key, rows_with_email, same_email_key, select_email_row
    def user(user_id, key, status="active"):
        return dict(user_id=user_id, email_normalized=key, status=status)
    legacy = user("a", "Alice@example.org")
    assert fold_email_key("Alice.B+x@xn--bcher-kva.example") == "alice.b+x@xn--bcher-kva.example"
    assert same_email_key("Alice@example.org", "alice@example.org")
    assert not same_email_key("alice@example.org", "alice@example.net")
    assert select_email_row([legacy, user("b", "bob@example.org")], "alice@example.org") is legacy
    assert select_email_row([legacy], "alice@example.net") is None
    twin = user("c", "ALICE@example.org", "pending")
    with pytest.raises(IdentityValidationError, match="email_ambiguous"):
        select_email_row([legacy, twin], "alice@example.org")
    # Twins stay reachable by their exact stored spelling (no lock-out of an
    # operator split before the rule); any other spelling is ambiguous.
    assert select_email_row([legacy, twin], "alice@example.org", " Alice@EXAMPLE.org") is legacy
    assert select_email_row([legacy, twin], "alice@example.org", "ALICE@example.org") is twin
    with pytest.raises(IdentityValidationError, match="email_ambiguous"):
        select_email_row([legacy, twin], "alice@example.org", "alice@example.org")
    # A deleted account keeps reserving its address but never makes a live one
    # ambiguous; alone, it is still returned so callers keep refusing it.
    deleted = user("d", "ALICE@example.org", "deleted")
    assert select_email_row([legacy, deleted], "alice@example.org") is legacy
    assert select_email_row([deleted], "alice@example.org") is deleted
    assert rows_with_email([legacy, deleted], "alice@example.org") == [legacy, deleted]


@pytest.mark.parametrize("email", [
    "", "x", "x@@example.org", "@example.org", "x@", " x y@example.org ",
    "x\n@example.org", "\vx@example.org", "x@example.org\u00a0", "x@example.org\x00",
    "x@exam\u200bple.org", "x@exam\ufe0fple.org", '"x"@example.org', "é@example.org", ".x@example.org",
    "x.@example.org", "x..y@example.org", "x@example.org.", "x@example.org\u3002", "x@.example.org",
    "x@example..org", "x@bad_domain.org", "x@-bad.org", "x@bad-.org",
    "x@" + "a" * 64 + ".org", "x" * 65 + "@example.org",
    "x" * 64 + "@" + ".".join(["a" * 63] * 3), None, 1, True,
])
def test_invalid_email_is_safely_refused(email):
    with pytest.raises(IdentityValidationError) as error:
        normalize_email(email, EmailPolicy(DOMAIN))
    assert str(error.value).startswith("email_")
    if isinstance(email, str) and len(email) > 3:
        assert email not in str(error.value)


def test_exact_email_lengths():
    local = "a" * 64
    domain = ".".join(["b" * 63, "c" * 63, "d" * 61])
    assert len(normalize_email(local + "@" + domain, EmailPolicy(DOMAIN)).key[2]) == 254
    with pytest.raises(IdentityValidationError):
        normalize_email(local + "@" + domain + "d", EmailPolicy(DOMAIN))


@pytest.mark.parametrize("association", ["none", "user", "service_account"])
def test_standalone_and_typed_associations(association):
    raw = bundle(association)
    value = parse_identity_set(raw)
    assert value.agents[0].agent_id == AGENT
    assert value.agents[0].association_kind == association
    assert {member.member_kind for member in value.member_references} == {"user", "agent"}
    raw["agents"][0]["associated_principal_id"] = OTHER
    raw["users"].clear()
    assert value.users[0].user_id == USER
    with pytest.raises(FrozenInstanceError):
        value.agents[0].association_kind = "user"


def test_retained_inactive_values_are_not_authorization():
    raw = bundle("user")
    raw["users"][0]["status"] = "deleted"
    raw["agents"][0]["status"] = "suspended"
    value = parse_identity_set(raw)
    assert value.users[0].status == "deleted"
    assert value.agents[0].associated_principal_id == USER


@pytest.mark.parametrize("path,value", [
    (("agents", 0, "associated_principal_id"), OTHER),
    (("agents", 0, "association_kind"), "group"),
    (("agents", 0, "authority_mode"), "unknown"),
    (("agents", 0, "agent_id"), USER),
    (("users", 0, "status"), "enabled"),
    (("users", 0, "revision"), True),
    (("users", 0, "revision"), 1.0),
    (("users", 0, "revision"), "1"),
    (("users", 0, "revision"), -1),
    (("users", 0, "user_id"), USER.upper()),
    (("users", 0, "user_id"), "00000000-0000-0000-0000-000000000000"),
    (("users", 0, "user_id"), "Alice@example.org"),
    (("member_references", 1, "member_kind"), "service_account"),
    (("member_references", 1, "member_id"), USER),
])
def test_corrupt_unrelated_identity_denies_whole_set(path, value):
    raw = bundle("user")
    raw[path[0]][path[1]][path[2]] = value
    with pytest.raises(IdentityValidationError):
        parse_identity_set(raw)


def test_none_is_intentional_not_a_dangling_association():
    raw = bundle()
    raw["users"] = []
    raw["service_accounts"] = []
    raw["member_references"] = [{"member_kind": "agent", "member_id": AGENT}]
    assert parse_identity_set(raw).agents[0].associated_principal_id is None
    raw["agents"][0]["associated_principal_id"] = USER
    with pytest.raises(IdentityValidationError):
        parse_identity_set(raw)


def test_unknown_fields_and_full_registry_are_not_ignored():
    sentinel = "synthetic-raw-secret-never-emit"
    for collection in (None, "users", "agents", "member_references"):
        raw = bundle()
        target = raw if collection is None else raw[collection][0]
        target[sentinel] = sentinel
        with pytest.raises(IdentityValidationError) as error:
            parse_identity_set(raw)
        assert sentinel not in str(error.value)
        assert sentinel not in repr(error.value)
    raw = bundle()
    raw.update(version=3, tokens=[])
    with pytest.raises(IdentityValidationError):
        parse_identity_set(raw)


def test_duplicate_and_missing_entries_refuse():
    for collection in ("users", "agents", "member_references"):
        raw = bundle()
        raw[collection].append(deepcopy(raw[collection][0]))
        with pytest.raises(IdentityValidationError):
            parse_identity_set(raw)
    raw = bundle()
    del raw["service_accounts"]
    with pytest.raises(IdentityValidationError):
        parse_identity_set(raw)


def test_identity_values_preserve_ids_without_display_attributes():
    raw = bundle()
    second = deepcopy(raw["agents"][0])
    second["agent_id"] = OTHER
    raw["agents"].append(second)
    value = parse_identity_set(raw)
    assert {agent.agent_id for agent in value.agents} == {AGENT, OTHER}
    updated = deepcopy(raw)
    updated["agents"][0]["revision"] += 1
    assert parse_identity_set(updated).agents[0].agent_id == value.agents[0].agent_id
    # These values deliberately do not accept name/email/credentials to infer identity.
    updated["agents"][0]["email"] = "Alice@example.org"
    with pytest.raises(IdentityValidationError):
        parse_identity_set(updated)


@pytest.mark.parametrize("bad", [None, [], True, {"users": []}])
def test_set_shape_is_strict(bad):
    with pytest.raises(IdentityValidationError):
        parse_identity_set(bad)


def test_capacity_and_collection_types_refuse_without_dropping():
    raw = bundle()
    raw["agents"] = raw["agents"] * 10_001
    with pytest.raises(IdentityValidationError, match="identity_capacity"):
        parse_identity_set(raw)
    raw = bundle()
    raw["users"] = tuple(raw["users"])
    with pytest.raises(IdentityValidationError):
        parse_identity_set(raw)
    value = parse_identity_set(bundle())
    with pytest.raises(IdentityValidationError):
        IdentitySet(list(value.users), value.service_accounts, value.agents, value.member_references)
    # Directly reconstructed objects are checked again, not trusted by class name.
    object.__setattr__(value.users[0], "revision", True)
    with pytest.raises(IdentityValidationError):
        IdentitySet(value.users, value.service_accounts, value.agents, value.member_references)


def test_normalized_value_does_not_accept_mutable_or_forged_keys():
    class AddressImpostor:
        def __eq__(self, other):
            return True

    for key in ([DOMAIN, 1, "x@example.org"], (DOMAIN, True, "x@example.org"),
                (DOMAIN, 1, "other@example.org"), (DOMAIN, 1, AddressImpostor())):
        with pytest.raises(IdentityValidationError):
            NormalizedEmail("x@example.org", key)


def test_no_runtime_storage_or_inference_imports(tmp_path):
    import idna
    import json
    from pathlib import Path
    import shutil
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "src/hivemind_identity", tmp_path / "hivemind_identity")
    # Same exact-package layout as the Graph Docker COPY. -I -S excludes
    # editable installs/PYTHONPATH; only staged source + direct idna dependency.
    script = (
        "import sys,json;sys.path[:0]=" + repr([str(tmp_path), str(Path(idna.__file__).parent.parent)]) + ";"
        "import hivemind_identity as h;"
        "v=h.normalize_email('Alice@bücher.example',h.EmailPolicy('" + DOMAIN + "'));"
        "print(json.dumps({'key':v.key,'loaded':[m for m in sys.modules if m.split('.')[0] in "
        "('live_mem','mcp_memory','hivemind_inference','mcp','boto3','httpx','httpx2')]}))"
    )
    result = subprocess.run([sys.executable, "-I", "-S", "-c", script],
                            cwd=tmp_path, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {"key": [DOMAIN, 1, "alice@xn--bcher-kva.example"], "loaded": []}
