"""Strict raw boundary: fixed refusals before any Mapping information loss.

These decoder and budget cases moved from the deleted registry JSON test module
(#1731); the strict decoder is now hivemind_identity.strict_json. Cases that
needed the retired v3 registry snapshot parser were deleted with it.
"""
import json
import pytest

from hivemind_identity import IdentityValidationError
from hivemind_identity.strict_json import _decode_registry_document, registry_budget, _scan_depth


def raw_refusal(data, code):
    with pytest.raises(IdentityValidationError, match="^directory_"+code+"$"):
        _decode_registry_document(data)


@pytest.mark.parametrize("data", [b'{"version":99,"version":3}', b'{"version":99,"\\u0076ersion":3}',
    b'{"x":{"revoked":true,"revoked":false}}', b'{"x":[{"a":1,"a":2}]}'])
def test_nested_unescaped_duplicate_keys_always_refuse(data):
    raw_refusal(data, "registry_duplicate_key")


@pytest.mark.parametrize("scalar", ["0.1", "1e999", "NaN", "Infinity", "-Infinity"])
def test_no_float_or_nonfinite_scalar_is_coerced(scalar):
    raw_refusal(('{"unrelated":'+scalar+'}').encode(), "registry_scalar")


@pytest.mark.parametrize("data,code", [(b'\xff', "registry_utf8"), ('{}'.encode('utf-16'), "registry_utf8"),
    (b'\xef\xbb\xbf{}', "registry_json"), (b'{', "registry_json"), (b'{}x', "registry_json"),
    (b'{"secret":"DO-NOT-LOG",}', "registry_json"), (b'1'+b'0'*5000, "registry_json")])
def test_raw_decoder_failures_have_fixed_redacted_diagnostics(data, code):
    raw_refusal(data, code)


@pytest.mark.parametrize("value", [bytearray(b'{}'), memoryview(b'{}'), '{}', None])
def test_raw_requires_exact_immutable_bytes(value):
    raw_refusal(value, "registry_bytes_type")


@pytest.mark.parametrize("value,code", [(2**63, "registry_integer"), (-1, "registry_integer"),
    (1.0, "registry_scalar"), ((1,), "registry_scalar"), (b"x", "registry_scalar"),
    ("x"*4097, "registry_string_capacity"), ("\ud800", "registry_unicode"),
    ({"\udfff": 1}, "registry_unicode"), ({1: 1}, "registry_key"),
    ({"k"*129: 1}, "registry_key"), ({str(n): 1 for n in range(65)}, "registry_object_capacity"),
    ([None]*2001, "registry_list_capacity")])
def test_mapping_budget_refusals_are_exact(value, code):
    with pytest.raises(IdentityValidationError, match="^directory_"+code+"$"):
        registry_budget(value)


@pytest.mark.parametrize("value", [True, False, None, 0, 2**63-1, "\x00\n", "💜",
    "x"*4096, {"k"*128: 1}, {str(n): 1 for n in range(64)}, [None]*2000])
def test_budget_equalities_and_legacy_bool_controls_are_valid(value):
    registry_budget(value)


def test_depth_and_nodes_have_independent_equal_boundary_witnesses():
    import hivemind_identity.strict_json as module
    value=0
    for _ in range(20): value=[value]
    registry_budget(value)
    with pytest.raises(IdentityValidationError, match="^directory_registry_tree_capacity$"):
        registry_budget([value])
    saved=module.MAX_NODES
    try:
        module.MAX_NODES=3
        registry_budget([0, 0])
        with pytest.raises(IdentityValidationError, match="^directory_registry_tree_capacity$"):
            registry_budget([0, 0, 0])
    finally:
        module.MAX_NODES=saved


def test_scan_ignores_brackets_and_escaped_quotes_inside_strings():
    _scan_depth(json.dumps(["["*100, '\\"}'*100]))
    _scan_depth('['*21+'0'+']'*21)  # container count=root depth+1; leaf checked after decode
    with pytest.raises(IdentityValidationError,match='^directory_registry_tree_capacity$'):
        _scan_depth('['*22+'0'+']'*22)
    raw_refusal(('['*22+'0'+']'*22).encode(), "registry_tree_capacity")
